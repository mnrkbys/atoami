# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The value of one column of the row a ``_ref`` names, read as ``query_records`` reads (docs/mcp/02-query-contract.md, the section on `_ref`; ADR-0201).

A ``run`` or ``reanalyze`` can give the same ``id`` to another row after the generation was checked, so the row is read inside the same
observed read as a query: the lock state and the store's fingerprint are checked before and after, and only a value read while both
matched the ``_ref``'s generation is returned. Any change is :class:`RefChanged`; the caller writes nothing of what it read.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.config import McpConfig, RuntimeConfig
from atoami.mcp.context import McpContext
from atoami.mcp.errors import ToolFailure
from atoami.mcp.query_profile import query_profile
from atoami.mcp.read_scope import fingerprint, observed_read, participating_stores
from atoami.mcp.record_sql import column_expr, decode_json, read_store
from atoami.runners.schema import PATTERN_B_CAPABILITIES as _PATTERN_B

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from atoami.mcp.row_ref import RowRef

_CHANGED = {"E_QUERY_STORE_CHANGED", "E_QUERY_STORE_BUSY"}


class RefChanged(Exception):  # noqa: N818 -- names what happened to the store, not a generic error
    """The store the ``_ref`` was taken from changed, or is being written, so the row it named cannot be told."""


class RefRowMissing(Exception):  # noqa: N818 -- the store holds no such row or column
    """The store, at the generation of the ``_ref``, has no row with those ids."""


def reader_context(cases_dir: Path) -> McpContext:
    """A context for a reader that has no server around it (the detached worker): only the cases directory matters to a read."""
    return McpContext(cases_dir=cases_dir, mcp_config=McpConfig(), runtime_config=RuntimeConfig())


def is_consistent(ref: RowRef) -> bool:
    """Whether the ids fit the Capability's layout: only a pattern-B row has a child."""
    return ref.child_id is None or ref.capability in _PATTERN_B


def row_conditions(ref: RowRef) -> list[tuple[str, list[Any]]]:
    """The conditions that pick the one row: its ids, and the source it was stored under (the parent's, for pattern B).

    A ``_ref`` with a child id for a flat Capability names no row (:func:`is_consistent`).
    """
    source = (f"{column_expr(ref.capability, '_source')} = ?", [ref.source])
    if ref.child_id is None and ref.capability in _PATTERN_B:
        return [("p.id = ?", [ref.row_id]), ("r.id IS NULL", []), source]
    if ref.child_id is None:
        return [("r.id = ?", [ref.row_id]), source]
    return [("p.id = ?", [ref.row_id]), ("r.id = ?", [ref.child_id]), source]


def read_row_value(cases_dir: Path, ref: RowRef, field: str) -> Any:  # noqa: ANN401 -- the stored value of a column
    """``field`` of the row ``ref`` names, decoded when it is a JSON column; :class:`RefChanged` or :class:`RefRowMissing` otherwise."""
    return _read_row(cases_dir, ref, [field], optional=())[field]


def read_row(cases_dir: Path, ref: RowRef) -> dict[str, Any]:
    """Every column of the row ``ref`` names, provenance first, under the same checks as :func:`read_row_value`.

    A column the row's store lacks gets no key.
    """
    fields = list(dict.fromkeys(["_host_id", "_artifact_id", "_source", *query_profile(ref.capability).fields]))
    return _read_row(cases_dir, ref, fields, optional=fields[3:])


def _read_row(cases_dir: Path, ref: RowRef, fields: list[str], *, optional: Collection[str]) -> dict[str, Any]:
    context = reader_context(cases_dir)
    key = f"{ref.host_id}/{ref.artifact_id}"
    profile = query_profile(ref.capability)

    def read() -> dict[str, Any] | None:
        # A missing row is carried out of the read and judged after the post-read checks: a store that changed meanwhile is the answer, not "no row".
        stores = participating_stores(context, ref.case_id, ref.capability, ref.host_id, ref.artifact_id)
        if not stores or not is_consistent(ref):
            return None
        rows = read_store(
            stores[0].path,
            ref.capability,
            fields=fields,
            conditions=row_conditions(ref),
            order="provenance",
            position=None,
            limit=1,
            optional=optional,
        )
        if not rows:
            return None
        return {name: decode_json(value) if name in profile.json_fields else value for name, value in rows[0].values.items()}

    try:
        row, _before = observed_read(
            context,
            case_id=ref.case_id,
            host_id=ref.host_id,
            capability=ref.capability,
            snapshot=lambda: fingerprint(context, ref.case_id, ref.capability, ref.host_id, ref.artifact_id),
            bound={key: ref.generation},
            read=read,
        )
    except ToolFailure as failure:
        if failure.error_object.error_code in _CHANGED:
            raise RefChanged from failure
        raise
    if row is None:
        raise RefRowMissing
    return row
