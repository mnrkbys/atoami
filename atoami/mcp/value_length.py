# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Bound the length of every string and the number of items of every array a returned row holds
(docs/mcp/02-query-contract.md「値の長さ」, ADR-0192, ADR-0205).

One function cuts a row; ``query_records``, ``query_by_intent`` and ``get_adhoc_result`` all call it, so the three
tools cut the same way. A string is returned from ``value_offset`` for at most ``max_value_chars`` characters (a
``str`` counts code points, which is how the contract counts, and is never split inside one). Object keys, numbers,
booleans and ``null`` are left alone, and so are the items the caller names as added by the server. A row that
had a value cut gets ``_truncated``: JSON Pointer (RFC 6901) of each value not returned whole, to its full length (for an array,
its number of items). An array with no array among its ancestors is returned from ``array_offset`` for at most ``max_array_items``
items first; the strings of the items returned are cut after that. An array inside an array is returned whole.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.mcp.errors import ToolFailure

if TYPE_CHECKING:
    from collections.abc import Collection

    from atoami.config import McpQueryConfig

TRUNCATED_KEY = "_truncated"
W_QUERY_VALUE_TRUNCATED = "W_QUERY_VALUE_TRUNCATED"


@dataclass(frozen=True, slots=True)
class ValueWindow:
    """What a request asks of each value: the characters of a string and the items of an array to return."""

    chars: int
    offset: int
    array_items: int
    array_offset: int


def _ranged(arguments: dict[str, Any], field: str, default: int, ceiling: int, *, floor: int = 1) -> int:
    """``arguments[field]`` between ``floor`` and ``ceiling``, the default when omitted; ``E_QUERY_INVALID_PARAM`` otherwise."""
    # JSON Schema's ``integer`` accepts ``1.0``, so go through ``int``.
    value = int(arguments.get(field, default))
    if not floor <= value <= ceiling:
        message = f"{field} must be between {floor} and {ceiling}"
        raise ToolFailure(error_code="E_QUERY_INVALID_PARAM", message=message, details={"field": field, field: ceiling})
    return value


def _offset(arguments: dict[str, Any], field: str) -> int:
    value = int(arguments.get(field, 0))
    if value < 0:
        message = f"{field} must be 0 or more"
        raise ToolFailure(error_code="E_QUERY_INVALID_PARAM", message=message, details={"field": field})
    return value


def resolve_value_window(settings: McpQueryConfig, arguments: dict[str, Any]) -> ValueWindow:
    """The request's window on each value: the defaults filled in, a value out of range refused."""
    return ValueWindow(
        chars=_ranged(arguments, "max_value_chars", settings.effective_default_value_chars, settings.max_value_chars),
        offset=_offset(arguments, "value_offset"),
        array_items=_ranged(arguments, "max_array_items", settings.effective_default_array_items, settings.max_array_items, floor=0),
        array_offset=_offset(arguments, "array_offset"),
    )


def _pointer_token(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def _cut(value: Any, pointer: str, window: ValueWindow, cut: dict[str, int], *, in_array: bool) -> Any:  # noqa: ANN401 -- a JSON value
    if isinstance(value, str):
        part = value[window.offset : window.offset + window.chars]
        if part != value:
            cut[pointer] = len(value)
        return part
    if isinstance(value, dict):
        return {key: _cut(item, f"{pointer}/{_pointer_token(str(key))}", window, cut, in_array=in_array) for key, item in value.items()}
    if isinstance(value, list):
        if in_array:
            return [_cut(item, f"{pointer}/{index}", window, cut, in_array=True) for index, item in enumerate(value)]
        first = window.array_offset
        # An item keeps its number in the whole array, whichever part is returned.
        returned = [
            _cut(item, f"{pointer}/{first + index}", window, cut, in_array=True)
            for index, item in enumerate(value[first : first + window.array_items])
        ]
        if len(returned) != len(value):
            cut[pointer] = len(value)
        return returned
    return value


def cut_row(row: dict[str, Any], *, window: ValueWindow, keep: Collection[str] = ()) -> bool:
    """Bound every array and cut every string in ``row`` (except the items named in ``keep``) in place; ``True`` when a value was not returned whole.

    The row gets ``_truncated`` only when it has such a value. Pointers are rooted at ``row``.
    """
    cut: dict[str, int] = {}
    for name in [name for name in row if name not in keep]:
        row[name] = _cut(row[name], f"/{_pointer_token(name)}", window, cut, in_array=False)
    if cut:
        row[TRUNCATED_KEY] = cut
    return bool(cut)
