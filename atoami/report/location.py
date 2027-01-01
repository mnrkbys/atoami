# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Where an observation is in its source, in a few words, from the locator and the declared unique key alone.

No Capability has a display rule of its own: a new one is covered by its declaration (docs/design/11-entrypoints.md「``export-report``仕様」).
"""

from __future__ import annotations

from typing import Any

from atoami.mcp.query_profile import identifying_columns, key_columns

_SOURCE_FILE = "source_file"
_ITEMS = {"hit": ("path", "offset"), "evidence_entry": ("path",), "memory_region": ("region_id",)}


def _equalities(where: dict[str, Any]) -> dict[str, Any]:
    """The columns ``where`` fixes to one value (``None`` for a null test)."""
    fixed: dict[str, Any] = {}
    for column, spec in where.items():
        if isinstance(spec, dict):
            if "eq" in spec:
                fixed[column] = spec["eq"]
            elif spec.get("is_null"):
                fixed[column] = None
        elif not isinstance(spec, list):
            fixed[column] = spec
    return fixed


def _row(locator: dict[str, Any]) -> list[tuple[str, Any]]:
    fixed = _equalities(locator.get("where") or {})
    capability = locator["capability"]
    keys = key_columns(capability)
    if keys:
        columns = list(dict.fromkeys([*([_SOURCE_FILE] if _SOURCE_FILE in keys else []), *identifying_columns(capability)]))
        if any(column not in fixed for column in columns):
            return []
    else:
        columns = list(fixed)
    return [("" if column == _SOURCE_FILE else column, fixed[column]) for column in columns]


def location(tool: str, locator: dict[str, Any], arguments: dict[str, Any]) -> list[tuple[str, Any]]:
    """``(label, value)`` pairs, the label empty where the value speaks for itself; empty when no short form can be made."""
    kind = locator["kind"]
    if kind == "row":
        return _row(locator)
    if kind == "adhoc_row":
        return [("", tool), ("row", locator["row"])]
    if kind == "group":
        return list(locator["group"].items())
    names = _ITEMS.get(kind)
    if names is not None:
        return [("" if name == "path" else name, locator[name]) for name in names if name in locator]
    path = arguments.get("path")
    return [("", path)] if path else []
