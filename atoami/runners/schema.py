# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Normalized store schema tables shared by all runners.

Every capability is declared once, as a :class:`~atoami.runners.capability_spec.CapabilitySpec` in
:mod:`atoami.runners.capabilities` (docs/design/08-runner-contract.md「Capability追加時の読み取り側実装ポイント」,
ADR-0141). The tables below are read-only views computed from that set, so the code that reads them does not change and no capability is
registered in them one by one. Two physical layouts exist (docs/design/10-normalized-schema.md):

* Pattern A — a single flat ``records`` table whose columns come from :data:`COMMON_COLUMNS` + :data:`CAPABILITY_COLUMNS`.
* Pattern B — one row per artifact file in a runner-owned parent table plus one row per timestamp event in ``records``. The parent
  shape is a :class:`ChildTableSpec`, so ``BaseRunner`` never hardcodes it.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.capability_spec import COMMON_COLUMNS
from atoami.runners.child_table import (
    CHILD_TIME_INDEX_SQL,
    INTEGER,
    JSON_ARRAY,
    JSON_OBJECT,
    NULLABLE_INTEGER,
    NULLABLE_JSON_OBJECT,
    NULLABLE_REAL,
    NULLABLE_TEXT,
    TEXT,
    ChildTableSpec,
    EventSource,
    ParentColumn,
    UniqueIndex,
)

__all__ = [
    "BOOLEAN_COLUMNS",
    "CAPABILITY_COLUMNS",
    "CAPABILITY_UNIQUE_COLUMNS",
    "CHILD_TABLE_SPECS",
    "CHILD_TIME_INDEX_SQL",
    "COMMON_COLUMNS",
    "HEX_COLUMNS",
    "INTEGER",
    "JSON_ARRAY",
    "JSON_COLUMNS",
    "JSON_OBJECT",
    "NULLABLE_INTEGER",
    "NULLABLE_JSON_OBJECT",
    "NULLABLE_REAL",
    "NULLABLE_TEXT",
    "PATTERN_B_CAPABILITIES",
    "TEXT",
    "TIMESTAMP_TEXT_COLUMNS",
    "TIME_INDEX_COLUMNS",
    "ChildTableSpec",
    "EventSource",
    "NormalizedStoreShape",
    "ParentColumn",
    "UniqueIndex",
    "normalized_store_shape",
]

#: Pattern A: the capability's own columns, in DDL order, each with its SQL type (:data:`COMMON_COLUMNS` come first).
CAPABILITY_COLUMNS = MappingProxyType({name: spec.flat.columns for name, spec in CAPABILITY_SPECS.items() if spec.flat is not None})

#: Pattern A: the columns of the UNIQUE constraint on ``records``, the quality assertion of docs/design/08「normalized.sqliteマージ規約」.
CAPABILITY_UNIQUE_COLUMNS = MappingProxyType({name: spec.flat.unique_key for name, spec in CAPABILITY_SPECS.items() if spec.flat is not None})

#: Pattern A: the columns that hold JSON text and are decoded when read.
JSON_COLUMNS = MappingProxyType({name: spec.flat.json_columns for name, spec in CAPABILITY_SPECS.items() if spec.flat is not None})

#: TEXT columns holding an ISO 8601 UTC instant, per capability, including the pattern-B child ``timestamp``.
#:
#: Storage type cannot tell these apart from ordinary text -- every one of them is TEXT -- and the difference decides which operators a
#: range filter may use (docs/design/10-normalized-schema.md).
TIMESTAMP_TEXT_COLUMNS = MappingProxyType({name: spec.timestamp_text_columns for name, spec in CAPABILITY_SPECS.items()})

#: INTEGER columns chapter 10 defines as holding only 0, 1 or null.
#:
#: Ordering them is meaningless, so they accept equality and null tests and nothing else.
BOOLEAN_COLUMNS = MappingProxyType({name: spec.boolean_columns for name, spec in CAPABILITY_SPECS.items()})

#: TEXT columns holding a number Volatility typed as ``Hex`` (``0x`` and 16 lowercase hex digits, docs/design/10-normalized-schema.md
#: 10.1). They are text for every operator, but they are addresses, offsets and handles, which differ on nearly every row, so they are no
#: aggregation axis and do not make a capability's rows evidence-derived text.
HEX_COLUMNS = MappingProxyType({name: spec.hex_columns for name, spec in CAPABILITY_SPECS.items() if spec.hex_columns is not None})

#: The column ``records_time_<capability>`` indexes together with ``id`` on a pattern-A store: the sortable member of the capability's time
#: axis, which is the ``*_unix_ms`` column where one is kept and the ISO text column otherwise. A capability without a time axis has no
#: entry and no index (docs/design/10-normalized-schema.md「共通規約」). Pattern-B stores index ``records(timestamp_unix_ms, id)`` from
#: their ChildTableSpec.
TIME_INDEX_COLUMNS = MappingProxyType({name: spec.time_index for name, spec in CAPABILITY_SPECS.items() if spec.time_index is not None})

#: Capability -> the declaration of its parent/child tables, for every pattern-B capability. The runner, the scheduler, the orphan cleanup
#: and the MCP read path all look a capability's layout up here, so one runner class can serve several capabilities and no capability's
#: layout is stated twice (docs/design/10-normalized-schema.md「パターンB」).
CHILD_TABLE_SPECS: MappingProxyType[str, ChildTableSpec] = MappingProxyType(
    {name: spec.child for name, spec in CAPABILITY_SPECS.items() if spec.child is not None}
)

#: The pattern-B capabilities, which appear in none of the pattern-A lookups above.
PATTERN_B_CAPABILITIES = frozenset(CHILD_TABLE_SPECS)


@dataclass(frozen=True, slots=True)
class NormalizedStoreShape:
    """The physical layout a completed store of one capability must have.

    Derived from the same declarations the writers build their DDL from -- the
    capability column tables for pattern A, the runner's own :class:`ChildTableSpec`
    for pattern B -- so it cannot fall behind them
    (docs/design/10-normalized-schema.md).
    """

    #: Every table the layout requires, mapped to the columns it must declare.
    tables: MappingProxyType[str, frozenset[str]]
    #: COUNT of the rows one ``_source`` owns, taking that source as its parameter.
    count_source_sql: str
    #: COUNT of the parent rows one ``_source`` owns, taking that source as its
    #: parameter. None for pattern A, whose records have no second table to count.
    count_source_parent_sql: str | None
    #: COUNT of one ``_source``'s rows whose ``_host_id``/``_artifact_id`` name
    #: something other than the expected pair. Takes the source, the expected host and
    #: the expected artifact, in that order.
    count_foreign_provenance_sql: str


def normalized_store_shape(capability: str) -> NormalizedStoreShape | None:
    """Return the shape ``capability``'s store must have, or None when none is declared.

    Pattern B needs the capability's ``CHILD_TABLE_SPECS`` entry, because the record's own fields live in the
    parent table rather than in ``records``: a store that lost the parent
    table holds event rows that refer to nothing, and checking only ``records`` would
    call that intact.  The link column comes from the same place for the same reason.

    A capability neither layout declares yields None. Answering "the store is wrong" there would reject a
    correct output for a reason that has nothing to do with the store.
    """
    child_spec = CHILD_TABLE_SPECS.get(capability)
    if child_spec is not None:
        return NormalizedStoreShape(
            tables=MappingProxyType(
                {
                    "records": frozenset({child_spec.link_column, *child_spec.child_columns}),
                    child_spec.parent_table: frozenset(child_spec.all_columns),
                },
            ),
            count_source_sql=child_spec.count_source_sql(),
            count_source_parent_sql=child_spec.count_source_parent_sql(),
            count_foreign_provenance_sql=child_spec.count_foreign_provenance_sql(),
        )
    columns = CAPABILITY_COLUMNS.get(capability)
    if columns is None:
        return None
    return NormalizedStoreShape(
        tables=MappingProxyType({"records": frozenset(COMMON_COLUMNS) | frozenset(columns)}),
        count_source_sql="SELECT COUNT(*) FROM records WHERE _source = ?",
        # Pattern A keeps the whole record in ``records``, so there is no second
        # table whose rows could go missing while that count stays right.
        count_source_parent_sql=None,
        # ``IS NOT`` rather than ``!=`` so a NULL provenance column counts as naming
        # something other than the expected value instead of dropping out of the
        # comparison (docs/design/10-normalized-schema.md「共通カラム」).
        count_foreign_provenance_sql="SELECT COUNT(*) FROM records WHERE _source = ? AND (_host_id IS NOT ? OR _artifact_id IS NOT ?)",
    )
