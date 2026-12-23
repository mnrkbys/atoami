# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The physical layout of a pattern-B (parent/child) normalized store (docs/design/10-normalized-schema.md「パターンB」, ADR-0008).

One row per artifact file lives in a parent table and one row per timestamp event in ``records``. A capability's layout is a
:class:`ChildTableSpec`, from which ``ChildTableRunner`` generates the DDL, the upsert and the JOIN, so ``BaseRunner`` never
hardcodes it. The specs themselves are part of each capability's declaration (:mod:`atoami.runners.capabilities`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from atoami.runners.common import safe_int

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence

#: The index a pattern-B ``records`` table carries on its event time axis.
CHILD_TIME_INDEX_SQL = 'CREATE INDEX IF NOT EXISTS "records_time" ON records (timestamp_unix_ms, id)'

DEFAULT_CHILD_ORDER_BY = ("p._source", "p.source_file", "r.timestamp_unix_ms", "r.timestamp")

CHILD_RECORD_COLUMNS = ("action", "timestamp", "timestamp_unix_ms")

CHILD_PARENT_META_COLUMNS = ("_host_id", "_artifact_id", "_source")

#: Parent columns that identify the row rather than carry data. The JOIN already emits
#: the scoping columns from their own aliases, so these are not exported a second time.
_PARENT_NON_DATA_COLUMNS = frozenset({"id", *CHILD_PARENT_META_COLUMNS})


@dataclass(frozen=True, slots=True)
class ParentColumn:
    """One column of a pattern-B parent table: its SQL type and its storage policy.

    The policy is declared rather than inferred, because it does not follow from the
    SQL type: ``pf_files.size`` is an INTEGER that becomes 0 when the record omits it
    while ``jumplist_files.mru`` is one that stays NULL.  The difference is
    load-bearing inside a unique key, where SQLite treats a NULL as making the row
    distinct, so a key column storing ``""`` deduplicates differently from one storing
    NULL (docs/design/08-runner-contract.md「normalized.sqliteマージ規約」).

    Use the module-level constants below rather than constructing this directly.
    """

    sql_type: str
    #: Stored when the record carries no value for this column.
    absent: Any
    #: Whether the runner hands over a Python object to serialize, rather than a scalar.
    json: bool = False

    def store(self, value: object) -> object:
        """Return ``value`` in the form this column stores."""
        if self.json:
            # A JSON column always holds an object or an array, so a string can only be
            # text the runner serialized itself; re-encoding it would double-escape it.
            if isinstance(value, str):
                return value
            stored = self.absent if value is None else value
            return None if stored is None else json.dumps(stored, ensure_ascii=False, separators=(",", ":"))
        if self.sql_type == "INTEGER":
            return safe_int(value, self.absent)
        if self.absent is None:
            if value is None:
                return None
            return float(value) if self.sql_type == "REAL" else str(value)  # type: ignore[arg-type]
        # Falsy values are absent values here: an empty string and a missing key mean
        # the same thing for a column whose absent form is "".
        return str(value) if value else self.absent


#: Text whose absent form is the empty string.
TEXT = ParentColumn(sql_type="TEXT", absent="")
#: Text that stays NULL when absent, keeping "not observed" apart from an empty value.
NULLABLE_TEXT = ParentColumn(sql_type="TEXT", absent=None)
#: An integer whose absent form is 0 (counts and sizes).
INTEGER = ParentColumn(sql_type="INTEGER", absent=0)
#: An integer that stays NULL when absent (MFT references, MRU rank).
NULLABLE_INTEGER = ParentColumn(sql_type="INTEGER", absent=None)
#: A real number that stays NULL when absent (SRUM's floating-point columns).
NULLABLE_REAL = ParentColumn(sql_type="REAL", absent=None)
#: A dict serialized to JSON text; absent becomes the empty object.
JSON_OBJECT = ParentColumn(sql_type="TEXT", absent={}, json=True)
#: A dict serialized to JSON text that stays NULL when absent (``_partition``, which only a disk-image input has).
NULLABLE_JSON_OBJECT = ParentColumn(sql_type="TEXT", absent=None, json=True)
#: A list serialized to JSON text; absent becomes the empty array.
JSON_ARRAY = ParentColumn(sql_type="TEXT", absent=[], json=True)


@dataclass(frozen=True, slots=True)
class EventSource:
    """Where a normalized record carries the timestamp events of its parent row.

    Declared so ``ChildTableRunner`` can write the child rows without the runner
    implementing ``_upsert_record``.  The three capabilities differ only in the key
    they use and in whether the action varies per event, which is what the two fields
    below capture.
    """

    key: str
    #: Fixed action, for a key holding bare timestamps.  None when the key already
    #: holds ``(action, timestamp)`` pairs because the action varies per event.
    action: str | None = None

    def rows(self, record: dict[str, Any]) -> list[tuple[str | None, str, tuple[object, ...]]]:
        """Return ``record``'s events as ``(action, timestamp, record column values)``.

        An event is a bare timestamp when the action is fixed and an ``(action, timestamp)`` pair otherwise; the action of
        a pair may be None, which is stored as NULL. A spec that declares ``record_columns`` appends their values to
        either form, in the order it declares them: ``(timestamp, *values)`` or ``(action, timestamp, *values)``.
        """
        rows: list[tuple[str | None, str, tuple[object, ...]]] = []
        for raw in record.get(self.key) or []:
            item = tuple(raw) if isinstance(raw, (tuple, list)) else (raw,)
            action, timestamp, *values = item if self.action is None else (self.action, *item)
            rows.append((None if action is None else str(action), str(timestamp), tuple(values)))
        return rows


@dataclass(frozen=True, slots=True)
class UniqueIndex:
    """A unique index on a pattern-B parent table.

    Declaring it here rather than as DDL lets the same declaration produce both the
    index SQLite enforces and the key ``_upsert_parent_row`` looks a row up by.  The
    two used to be written separately and had nothing making them agree (ADR-0008).
    """

    name: str
    columns: tuple[str, ...]

    def create_sql(self, parent_table: str) -> str:
        """Return the CREATE UNIQUE INDEX statement for this index."""
        columns_sql = ", ".join(f'"{column}"' for column in self.columns)
        return f'CREATE UNIQUE INDEX IF NOT EXISTS "{self.name}" ON "{parent_table}" ({columns_sql})'


@dataclass(frozen=True, slots=True)
class ChildTableSpec:
    """Physical layout of a pattern-B (parent/child) normalized store.

    Declared as a class attribute on the runner that owns the tables.  This is the
    single declaration of the physical schema: ``ChildTableRunner`` generates the
    DDL, the unique indexes, the upsert values and the JSON decode map from it, so a
    column is named once (docs/design/10-normalized-schema.md「パターンB」, ADR-0008).

    Attributes:
        parent_table: Table holding one row per artifact file (e.g. ``pf_files``).
        link_column: Foreign key on ``records`` pointing at ``parent_table.id``.
        parent_columns: Data columns in DDL order, each mapped to its
            :class:`ParentColumn`.  ``id`` and the three meta columns are common to
            every pattern-B table and are supplied by :meth:`create_parent_table_sql`.
        unique_indexes: Unique indexes guaranteeing parent-row identity.
        events: Where a record carries the timestamp events of its parent row.
        order_by: ``ORDER BY`` terms using the ``p`` (parent) / ``r`` (records) aliases.
        record_columns: Columns the child ``records`` table carries besides ``action`` and the timestamp
            (``ual_client_access.accesses``). Each event supplies their values (:meth:`EventSource.rows`).
    """

    parent_table: str
    link_column: str
    parent_columns: MappingProxyType[str, ParentColumn]
    events: EventSource
    unique_indexes: tuple[UniqueIndex, ...] = ()
    order_by: tuple[str, ...] = DEFAULT_CHILD_ORDER_BY
    record_columns: MappingProxyType[str, ParentColumn] = MappingProxyType({})

    @property
    def child_columns(self) -> tuple[str, ...]:
        """Every column of the child ``records`` table that holds the event, in DDL order."""
        return (*CHILD_RECORD_COLUMNS, *self.record_columns)

    def stored_event_values(self, values: Sequence[object]) -> tuple[object, ...]:
        """Return an event's ``record_columns`` values in the form each column stores."""
        return tuple(column.store(value) for column, value in zip(self.record_columns.values(), values, strict=False))

    @property
    def json_columns(self) -> dict[str, Any]:
        """Parent columns holding JSON text, mapped to the value an empty cell decodes to.

        Derived from the column declarations so the read path cannot disagree with what
        the write path serialized.
        """
        return {name: column.absent for name, column in self.parent_columns.items() if column.json}

    @property
    def all_columns(self) -> dict[str, ParentColumn]:
        """Every column the parent row carries, meta columns first, in DDL order."""
        meta = dict.fromkeys(CHILD_PARENT_META_COLUMNS, TEXT)
        return {**meta, **self.parent_columns}

    def create_parent_table_sql(self) -> str:
        """Return the DDL of the parent table."""
        definitions = ", ".join(f'"{name}" {column.sql_type}' for name, column in self.all_columns.items())
        return f'CREATE TABLE IF NOT EXISTS "{self.parent_table}" (id INTEGER PRIMARY KEY, {definitions})'

    def create_index_sql(self) -> tuple[str, ...]:
        """Return the DDL of every unique index on the parent table and the records time index."""
        return (*(index.create_sql(self.parent_table) for index in self.unique_indexes), CHILD_TIME_INDEX_SQL)

    def row_values(self, record: dict[str, Any]) -> dict[str, object]:
        """Return the parent row ``record`` writes, each column in its stored form."""
        return {name: column.store(record.get(name)) for name, column in self.all_columns.items()}

    def parent_data_columns(self, cursor: sqlite3.Cursor) -> tuple[str, ...]:
        """Return the parent table's data columns, in the order its DDL declares them.

        Derived rather than declared: a second list would have to be kept in step with
        the DDL by hand, and a column missing from it is stored but silently dropped
        from ``normalized.json``.
        """
        rows = cursor.execute(f'PRAGMA table_info("{self.parent_table}")').fetchall()
        ordered = sorted(rows, key=lambda row: row[0])
        return tuple(str(row[1]) for row in ordered if str(row[1]) not in _PARENT_NON_DATA_COLUMNS)

    def output_columns(self, parent_columns: Sequence[str]) -> tuple[str, ...]:
        """Record keys produced by :meth:`select_sql`, in the same order."""
        return (*CHILD_PARENT_META_COLUMNS, *self.child_columns, *parent_columns)

    def create_records_table_sql(self) -> str:
        """Return the DDL of the child ``records`` table.

        Identical for every pattern-B capability apart from the link column, so it is
        generated here instead of being restated in each runner's ``_ensure_tables``.
        """
        return (
            "CREATE TABLE IF NOT EXISTS records ("
            "id INTEGER PRIMARY KEY, "
            f"{self.link_column} INTEGER, "
            "action TEXT, "
            "timestamp TEXT, "
            "timestamp_unix_ms INTEGER, "
            f"{''.join(f'"{name}" {column.sql_type}, ' for name, column in self.record_columns.items())}"
            f"FOREIGN KEY ({self.link_column}) REFERENCES {self.parent_table}(id)"
            ")"
        )

    def select_sql(self, parent_columns: Sequence[str]) -> str:
        """Return the join that reads every event row with its parent file row, and a parent with no event as one row without a time.

        An outer join from the parent, as the MCP tools read the store (docs/mcp/02-query-contract.md「パターンBの読み取り」): the
        compatibility export must not lose the rows that record no time.
        """
        selected = [
            *(f"p.{column}" for column in CHILD_PARENT_META_COLUMNS),
            *(f"r.{column}" for column in self.child_columns),
            *(f'p."{column}"' for column in parent_columns),
        ]
        return (
            f"SELECT {', '.join(selected)} "  # noqa: S608 -- identifiers come from a frozen spec, not user input
            f"FROM {self.parent_table} AS p "
            f"LEFT JOIN records AS r ON r.{self.link_column} = p.id "
            f"ORDER BY {', '.join(self.order_by)}"
        )

    def delete_source_sql(self) -> tuple[str, str]:
        """Return the (events, parent rows) DELETE statements for one ``_source``."""
        return (
            (
                f"DELETE FROM records WHERE {self.link_column} IN "  # noqa: S608 -- see select_sql
                f"(SELECT id FROM {self.parent_table} WHERE _source = ?)"
            ),
            f"DELETE FROM {self.parent_table} WHERE _source = ?",  # noqa: S608 -- see select_sql
        )

    def count_source_sql(self) -> str:
        """Return the COUNT of event rows belonging to one ``_source``."""
        return (
            f"SELECT COUNT(*) FROM records WHERE {self.link_column} IN "  # noqa: S608 -- see select_sql
            f"(SELECT id FROM {self.parent_table} WHERE _source = ?)"
        )

    def count_source_parent_sql(self) -> str:
        """Return the COUNT of parent rows belonging to one ``_source``.

        A separate quantity from the event count above, not a proxy for it. A parent
        row is written whether or not the record carried any timestamp event -- a
        Prefetch file with no run times, a shortcut with none of the stamps this
        capability models -- so an eventless parent row contributes nothing to
        :meth:`count_source_sql` and its loss moves no count that is derived from
        ``records`` (docs/design/10-normalized-schema.md「パターンB」).
        """
        return f'SELECT COUNT(*) FROM "{self.parent_table}" WHERE _source = ?'  # noqa: S608 -- see select_sql

    def count_foreign_provenance_sql(self) -> str:
        """Return the COUNT of one ``_source``'s rows that name another host or artifact.

        Asked of the parent table rather than ``records``: the scoping columns live on
        the parent row, and the event rows carry only the link to it.

        Takes the source, the expected host and the expected artifact, in that order.
        ``IS NOT`` rather than ``!=`` so a row whose provenance column is NULL counts as
        naming something other than the expected value instead of dropping out of the
        comparison.
        """
        return (
            f'SELECT COUNT(*) FROM "{self.parent_table}" '  # noqa: S608 -- see select_sql
            f"WHERE _source = ? AND (_host_id IS NOT ? OR _artifact_id IS NOT ?)"
        )

    def insert_event_sql(self) -> str:
        """Return the INSERT that appends one timestamp event for a parent row."""
        columns = [self.link_column, *self.child_columns]
        return (
            f"INSERT INTO records ({', '.join(columns)}) "  # noqa: S608 -- see select_sql
            f"VALUES ({', '.join('?' for _ in columns)})"
        )


#: The child ``records`` column every pattern-B capability with two or more times shares: which of the row's times the child is.
TIME_KIND = MappingProxyType({"time_kind": TEXT})
#: Every time of these rows is given as an ``(action, timestamp, time_kind)`` event (ADR-0073).
TIME_EVENTS = EventSource(key="events")
