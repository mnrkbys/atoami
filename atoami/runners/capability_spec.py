# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The declaration of one capability: its physical schema, the notes on its values, its time axis and what MCP reads of it.

A capability is declared once, as a :class:`CapabilitySpec`, and the tables the rest of the code reads (``CAPABILITY_COLUMNS``,
``CAPABILITY_UNIQUE_COLUMNS``, ``CAPABILITY_DEFAULT_FIELDS`` and the others) are views computed from the whole set
(docs/design/08-runner-contract.md「Capability追加時の読み取り側実装ポイント」, ADR-0141). A declaration checks itself when it is built, so an
inconsistent one fails at import instead of at query time or never.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from atoami.runners.child_table import ChildTableSpec

#: The columns every pattern-A ``records`` table starts with, before the capability's own.
COMMON_COLUMNS = MappingProxyType(
    {
        "_host_id": "TEXT",
        "_artifact_id": "TEXT",
        "_source": "TEXT",
        "action": "TEXT",
    },
)

#: The columns that say which artifact a row belongs to; every capability's rows carry them, in either layout.
PROVENANCE_FIELDS = ("_host_id", "_artifact_id", "_source")


@dataclass(frozen=True, slots=True)
class FlatSchema:
    """The physical schema of a pattern-A capability: one flat ``records`` table (docs/design/10-normalized-schema.md「パターンA」)."""

    #: The capability's own columns, in DDL order, each with its SQL type. :data:`COMMON_COLUMNS` come first and are not listed.
    columns: Mapping[str, str]
    #: The UNIQUE key of ``records``, the quality assertion that catches a repeated row (docs/design/08「normalized.sqliteマージ規約」). Required.
    unique_key: tuple[str, ...]
    #: The columns that hold JSON text and are decoded when read.
    json_columns: frozenset[str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", MappingProxyType(dict(self.columns)))
        object.__setattr__(self, "unique_key", tuple(self.unique_key))
        object.__setattr__(self, "json_columns", frozenset(self.json_columns))


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    """Everything a capability is: declared once and validated when built."""

    name: str
    #: The projection a read gives without ``fields``, and the columns ``summarize_records`` accepts as an axis
    #: (docs/mcp/08-capability-query-profile.md).
    default_fields: tuple[str, ...]
    summarizable_fields: tuple[str, ...]
    #: Exactly one of the two layouts: the flat table of pattern A, or the parent/child tables of pattern B.
    flat: FlatSchema | None = None
    child: ChildTableSpec | None = None
    #: The TEXT columns that hold an ISO 8601 instant, the INTEGER columns that hold 0, 1 or null, and the TEXT columns that
    #: hold a ``Hex`` number: the three facts a column's storage type carries nothing of (docs/mcp/08「`field_types`」). Only the memory
    #: capabilities have ``Hex`` values, so the others leave ``hex_columns`` as None.
    timestamp_text_columns: frozenset[str] = frozenset()
    boolean_columns: frozenset[str] = frozenset()
    hex_columns: frozenset[str] | None = None
    #: The time axis a ``from`` / ``to`` range acts on: the text column and its ``*_unix_ms`` companion, or empty where there is
    #: no single axis. The time index of a pattern-A store follows from the last of them.
    time_field: tuple[str, ...] = ()
    #: The capability that holds the times this one does not take as an axis (``mft_entries`` -> ``file_timeline``).
    time_alternative: str | None = None
    #: Whether a row holds text taken from the evidence; False for a capability whose values are numbers and flags only.
    evidence_derived: bool = True
    fields: tuple[str, ...] = field(init=False, default=())

    def __post_init__(self) -> None:
        if (self.flat is None) == (self.child is None):
            msg = f"capability {self.name!r} must declare exactly one of a flat schema and a child table spec"
            raise ValueError(msg)
        for attribute in ("default_fields", "summarizable_fields", "time_field"):
            object.__setattr__(self, attribute, tuple(getattr(self, attribute)))
        for attribute in ("timestamp_text_columns", "boolean_columns"):
            object.__setattr__(self, attribute, frozenset(getattr(self, attribute)))
        if self.hex_columns is not None:
            object.__setattr__(self, "hex_columns", frozenset(self.hex_columns))
        object.__setattr__(self, "fields", self._fields())
        self._validate()

    def _fields(self) -> tuple[str, ...]:
        """Every projectable column: the common ones and the capability's, or the provenance, child and parent columns."""
        if self.flat is not None:
            return (*COMMON_COLUMNS, *self.flat.columns)
        assert self.child is not None  # noqa: S101 -- exactly one layout, checked above
        return (*PROVENANCE_FIELDS, *self.child.child_columns, *self.child.parent_columns)

    def _validate(self) -> None:
        own = set(self.fields)
        if self.flat is not None:
            if not self.flat.unique_key:
                msg = f"capability {self.name!r}: a flat capability needs a unique key"
                raise ValueError(msg)
            self._within(own, "unique key", self.flat.unique_key)
            self._within(own, "JSON column", self.flat.json_columns)
        if self.child is not None:
            parent = set(self.child.all_columns)
            if not self.child.unique_indexes:
                msg = f"capability {self.name!r}: a pattern-B capability needs a unique index on its parent table"
                raise ValueError(msg)
            for index in self.child.unique_indexes:
                # The parent table's own columns, not the projectable union: ``timestamp`` is a column of ``records``.
                self._within(parent, f"unique index {index.name!r} column", index.columns)
        self._within(own, "timestamp text column", self.timestamp_text_columns)
        self._within(own, "boolean column", self.boolean_columns)
        self._within(own, "hex column", self.hex_columns or frozenset())
        self._within(own, "time field", self.time_field)
        self._within(own, "default field", self.default_fields)
        self._within(own, "summarizable field", self.summarizable_fields)

    def _within(self, own: set[str], what: str, names: tuple[str, ...] | frozenset[str]) -> None:
        unknown = sorted(name for name in names if name not in own)
        if unknown:
            msg = f"capability {self.name!r}: {what} names {unknown}, which are not columns of its own schema"
            raise ValueError(msg)

    @property
    def time_index(self) -> str | None:
        """The column ``records_time_<capability>`` indexes on a pattern-A store: the sortable member of the time axis, or None."""
        return self.time_field[-1] if self.flat is not None and self.time_field else None
