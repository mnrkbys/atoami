# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Opaque continuation cursors for the paged discovery tools.

A cursor is the position after which the next page starts plus everything that makes that
position mean something: which tool issued it, the normalized query it was issued for, and
the generation of what it enumerated (docs/mcp/02-query-contract.md「ページング契約」). The
text is base64url JSON. An argument whose value is long is carried as its SHA-256 instead (ADR-0223). It is opaque to callers and unsigned: the server has nothing to
protect with a signature (docs/mcp/02-query-contract.md), so a tampered cursor can only
turn into another valid request or into ``E_QUERY_CURSOR_INVALID``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from atoami.mcp.errors import ToolFailure
from atoami.mcp.query_profile import NORMALIZED_SCHEMA_VERSION

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

_FORMAT = 1
#: The largest value of a bound argument a cursor carries as it is, in bytes of its :func:`canonical_json`; a longer one is carried as its SHA-256.
_INLINE_BYTES = 256
#: A condition of a bound ``where`` is ``[field, operator, value]`` (record_sql.binding_of).
_CONDITION_PARTS = 3

#: Why a cursor was refused (``details.reason`` of ``E_QUERY_CURSOR_INVALID``, docs/mcp/02-query-contract.md「カーソルが束縛するもの」).
Reason = Literal["undecodable", "other_tool", "schema_version", "arguments_differ", "case_generation"]
UNDECODABLE: Reason = "undecodable"
OTHER_TOOL: Reason = "other_tool"
SCHEMA_VERSION: Reason = "schema_version"
ARGUMENTS_DIFFER: Reason = "arguments_differ"
CASE_GENERATION: Reason = "case_generation"


def cursor_invalid(reason: Reason, mismatched_arguments: Sequence[str] | None = None) -> ToolFailure:
    """``E_QUERY_CURSOR_INVALID`` with the reason and, for ``arguments_differ``, the names (never the values) of the arguments that differ."""
    details: dict[str, Any] = {"reason": reason}
    if reason == ARGUMENTS_DIFFER:
        names = sorted(mismatched_arguments or ())
        details["mismatched_arguments"] = names
        listed = ", ".join(names)
        message = (
            f"the cursor continues the call it was issued for, and {listed} differ from it; "
            f"call again with the same {listed}, or without a cursor to start a new query"
        )
    else:
        cause = {
            "undecodable": "cannot be decoded",
            "other_tool": "was issued by another tool",
            "schema_version": "was issued under another normalized schema version",
            "case_generation": "was issued for a case that has been deleted and created again",
        }[reason]
        message = f"the cursor {cause}; a cursor continues the call it was issued for, so call again without a cursor to start a new query"
    return ToolFailure(error_code="E_QUERY_CURSOR_INVALID", message=message, details=details)


def canonical_json(value: Any) -> bytes:  # noqa: ANN401 -- any JSON value
    """``value`` as the one JSON spelling sizes and digests are taken from: no spaces, keys sorted, non-ASCII as UTF-8 (a lone surrogate as three bytes)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8", "surrogatepass")


def _compared_number(text: str) -> int | float:
    number = float(text)
    return int(number) if number.is_integer() else number


def _comparable(name: str, value: Any) -> Any:  # noqa: ANN401 -- any JSON value, from a call or from an edited cursor
    """A bound value as it is compared and digested: a float equal to an integer is that integer, and the members of a ``where`` list are sorted after that.

    The two spellings of a number select the same rows, but ``repr``, which orders the members of a list, can put them apart.
    """
    value = json.loads(json.dumps(value), parse_float=_compared_number)
    if name == "where" and isinstance(value, list):
        for entry in value:
            if isinstance(entry, list) and len(entry) == _CONDITION_PARTS and isinstance(entry[2], list):
                entry[2].sort(key=repr)
    return value


def _digest(name: str, value: Any) -> str:  # noqa: ANN401 -- see _comparable
    return base64.urlsafe_b64encode(hashlib.sha256(canonical_json(_comparable(name, value))).digest()).decode("ascii").rstrip("=")


def bound_members(query: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The members of a cursor that bind ``query``: ``query`` for the short values and, only when there is a long one, ``digests`` (ADR-0223).

    Digests have a member of their own, so a value that looks like a digest is never taken for one.
    """
    values: dict[str, Any] = {}
    digests: dict[str, str] = {}
    for name, value in query.items():
        if len(canonical_json(value)) <= _INLINE_BYTES:
            values[name] = value
        else:
            digests[name] = _digest(name, value)
    return {"query": values, "digests": digests} if digests else {"query": values}


def binds_as_issued(query: object, digests: object) -> bool:
    """Whether ``query`` and ``digests`` have the shape :func:`bound_members` gives: no long value as it is, and each digest a string."""
    if not isinstance(query, dict) or not isinstance(digests, dict) or not all(isinstance(item, str) for item in digests.values()):
        return False
    try:
        return all(len(canonical_json(value)) <= _INLINE_BYTES for value in query.values())
    except RecursionError:
        return False  # an edited value nested deeper than any argument is


def mismatched_arguments(bound: dict[str, Any], digests: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """The sorted names of the arguments whose normalized value differs from what a cursor binds, or that only one side has.

    What the cursor holds for an argument decides how it is compared: its value with the value, its digest with the
    digest of the current value, however long that one is written.
    """

    def differs(name: str) -> bool:
        if name not in current or (name in bound) == (name in digests):
            return True
        if name in digests:
            return digests[name] != _digest(name, current[name])
        return _comparable(name, bound[name]) != _comparable(name, current[name])

    return sorted(name for name in bound.keys() | digests.keys() | current.keys() if differs(name))


def require_same_query(bound: dict[str, Any], digests: dict[str, Any], current: dict[str, Any]) -> None:
    """Require that a cursor's ``query`` and ``digests`` bind ``current``, naming the arguments that differ."""
    # Through JSON and back, so a tuple or a non-string key compares the way the cursor carried it.
    if names := mismatched_arguments(bound, digests, json.loads(json.dumps(current))):
        raise cursor_invalid(ARGUMENTS_DIFFER, names)


@dataclass(frozen=True, slots=True)
class Cursor:
    """What a continuation cursor binds."""

    #: The generation the first page was read from (case-set generation or ``updated_at``).
    generation: str
    #: The identifier of the last item already returned; the next page starts after it.
    after: str


def encode_cursor(*, tool: str, query: dict[str, Any], generation: str, after: str) -> str:
    payload = {"v": _FORMAT, "tool": tool, **bound_members(query), "generation": generation, "after": after}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _read(text: str) -> Any:  # noqa: ANN401 -- whatever JSON the text holds
    try:
        return json.loads(base64.urlsafe_b64decode((text + "=" * (-len(text) % 4)).encode("ascii")).decode("utf-8"))
    except (binascii.Error, UnicodeError, ValueError, RecursionError):  # RecursionError: nested deeper than the decoder goes
        return None


def _require_issued_by(payload: Any, tool: str) -> None:  # noqa: ANN401 -- see _read
    """Another tool's cursor is that, whatever shape its payload has: the tools' cursors carry different members."""
    if isinstance(payload, dict) and isinstance(payload.get("tool"), str) and payload["tool"] != tool:
        raise cursor_invalid(OTHER_TOOL)


def decode_cursor(text: str, *, tool: str, query: dict[str, Any]) -> Cursor:
    """Decode ``text`` and require that it was issued by ``tool`` for exactly ``query``.

    Carrying a cursor over to a different query would read another result set from the
    middle, so a mismatch is as invalid as a cursor that does not decode. ``query`` is keyed by
    the tool's argument names, so a mismatch can name them (``details.mismatched_arguments``).
    """
    payload = _read(text)
    _require_issued_by(payload, tool)
    if (
        not isinstance(payload, dict)
        or payload.get("v") != _FORMAT
        or not isinstance(payload.get("tool"), str)
        or not binds_as_issued(payload.get("query"), payload.get("digests", {}))
        or not isinstance(payload.get("generation"), str)
        or not isinstance(payload.get("after"), str)
    ):
        raise cursor_invalid(UNDECODABLE)
    require_same_query(payload["query"], payload.get("digests", {}), query)
    return Cursor(generation=payload["generation"], after=payload["after"])


@dataclass(frozen=True, slots=True)
class StoreCursor:
    """A cursor over normalized stores: the stores' fingerprints and, for a continuation, the keyset position.

    ``position`` is ``None`` for a *start* cursor (``count_only`` issues one, to be presented without ``count_only``): it reads from the first row
    of the result set and carries no position (docs/mcp/02-query-contract.md「カーソルの種類と受理」).
    """

    #: ``host/artifact -> digest`` of every participating store when the cursor was issued.
    stores: dict[str, str]
    position: list[Any] | None


def encode_store_cursor(*, tool: str, query: dict[str, Any], schema_version: str, stores: dict[str, str], position: list[Any] | None) -> str:
    payload = {"v": _FORMAT, "tool": tool, **bound_members(query), "schema_version": schema_version, "stores": stores, "position": position}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class _StoreCursorPayload(BaseModel):
    """The only shape a store cursor may have once decoded; everything the cursor carries is checked here.

    Strict, with every key but ``digests`` required and no others: a cursor is unsigned and may be edited, and an edit may
    turn it into another valid request or into ``E_QUERY_CURSOR_INVALID``, never into an internal failure
    (docs/mcp/02-query-contract.md「ページング契約」). Whatever this model accepts is safe to hand to the
    query: a position value is NULL, an integer SQLite can store, or text that has a UTF-8 form.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    v: Literal[1]
    tool: str
    query: dict[str, Any]
    digests: dict[str, str] = Field(default_factory=dict)
    schema_version: str
    #: ``host/artifact -> digest`` (``capability/host/artifact`` for a read that spans Capabilities); no id contains ``/``.
    stores: dict[Annotated[str, StringConstraints(pattern=r"^[^/]+(/[^/]+){1,2}$")], str]
    position: list[_PositionValue] | None


def _utf8_text(value: str) -> str:
    value.encode("utf-8")
    return value


_PositionValue = Annotated[int, Field(strict=True, ge=-(2**63), le=2**63 - 1)] | Annotated[str, AfterValidator(_utf8_text)] | None


def decode_store_cursor(text: str, *, tool: str, query: dict[str, Any], position_length: int | Collection[int]) -> StoreCursor:
    """Decode ``text``, requiring that ``tool`` issued it for exactly ``query`` under this ``schema_version``.

    This is the one boundary: any failure to read the cursor, in any layer, is ``E_QUERY_CURSOR_INVALID``, with the reason
    in ``details`` (``other_tool`` and ``schema_version`` are checked before the query, so a stale cursor is not blamed on arguments).
    ``position_length`` is the number of columns of the query's total order -- or, for a read whose rows come
    from several Capabilities, the set of lengths those Capabilities' orders have; a position of another length
    was not produced by this query.
    """
    lengths = {position_length} if isinstance(position_length, int) else set(position_length)
    raw = _read(text)
    _require_issued_by(raw, tool)
    try:
        payload = _StoreCursorPayload.model_validate(raw)
    except (ValueError, TypeError):
        raise cursor_invalid(UNDECODABLE) from None
    if not binds_as_issued(payload.query, payload.digests):
        raise cursor_invalid(UNDECODABLE)
    if payload.schema_version != NORMALIZED_SCHEMA_VERSION:
        raise cursor_invalid(SCHEMA_VERSION)
    require_same_query(payload.query, payload.digests, query)
    if payload.position is not None and len(payload.position) not in lengths:
        raise cursor_invalid(UNDECODABLE)  # a position of another length was not produced by this query
    return StoreCursor(stores=payload.stores, position=payload.position)


def page_after[T](items: Sequence[T], *, key: Callable[[T], str], after: str | None, limit: int) -> tuple[list[T], bool]:
    """Return the ``limit`` items following ``after`` in a list sorted ascending by ``key``, and whether more remain.

    The position is a key, never an offset: an item inserted or removed before it does not
    shift what the next page returns. Whether such a change is tolerable is the caller's
    business (it binds a generation); this only reads the position correctly.
    """
    remaining = [item for item in items if after is None or key(item) > after]
    return remaining[:limit], len(remaining) > limit
