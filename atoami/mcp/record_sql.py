# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""SQL for one store, and the ordered merge across stores (ADR-0025).

A query reads each participating ``normalized.sqlite`` with its own statement and merges the
results in Python; stores are not ``ATTACH``ed into one connection and no second query engine sits
on top (docs/mcp/02-query-contract.md「複数ストアの併合」). Everything that decides *which rows in
which order* lives here, and it is built only from the Capability profile and the validated query,
so no identifier in a statement ever comes from the caller.

Ordering is a total order (docs/mcp/02-query-contract.md「ソート契約」) and paging is keyset: the
cursor carries the order-key values of the last row returned and the next page starts strictly
after them. Because order-key columns can be ``NULL`` (a UNIQUE column that allows it, or a
missing timestamp), "after" is written null-aware rather than with a bare ``>``.
"""

from __future__ import annotations

import heapq
import json
import operator as operator_module
import re
import sqlite3
from collections.abc import Hashable
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import islice
from typing import TYPE_CHECKING, Any

from atoami.mcp.errors import disk_full_failure, store_outdated
from atoami.mcp.query_profile import child_record_fields, order_key, query_profile
from atoami.runners.schema import CHILD_TABLE_SPECS, PATTERN_B_CAPABILITIES

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Iterator, Mapping, Sequence
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class Condition:
    """One validated predicate: ``field``, an operator of docs/mcp/08 「演算子の語彙」, and its operand.

    ``value`` is already the type the column stores (an int for ``*_unix_ms``, the normalized
    ISO text for a timestamp column); a text match (``prefix``, ``contains`` and their negations) holds a tuple of case-folded
    strings. ``text`` marks a free-text column, whose comparisons ignore
    case; an instant is compared as stored.
    """

    field: str
    operator: str
    value: Any = None
    text: bool = False


@dataclass(frozen=True, slots=True)
class Term:
    """One column of the total order, with the direction and where a ``NULL`` sorts."""

    expr: str
    desc: bool
    nulls_first: bool


@dataclass(frozen=True, slots=True)
class Row:
    """A row read from one store: the requested fields, and the order-key values that place it."""

    values: dict[str, Any]
    key: list[Any]


def _fold(value: Any) -> Any:  # noqa: ANN401 -- SQLite hands any stored value to a user function
    return value.casefold() if isinstance(value, str) else value


def _starts_with(value: Any, prefixes: tuple[str, ...]) -> int | None:  # noqa: ANN401 -- see _fold
    return None if value is None else int(str(value).casefold().startswith(prefixes))


def _contains(value: Any, needles: tuple[str, ...]) -> int | None:  # noqa: ANN401 -- see _fold
    if value is None:
        return None
    text = str(value).casefold()
    return int(any(needle in text for needle in needles))


def _value_texts(cell: str) -> Iterator[str]:
    """The case-folded text of every value in a JSON cell, keys left out; a cell that is not JSON is one value as it is stored."""
    try:
        # A number keeps the token the cell holds: a float would respell it (0.000001 as 1e-06, 1e400 as Infinity).
        document = json.loads(cell, parse_int=str, parse_float=str, parse_constant=str)
    except (ValueError, RecursionError):
        yield cell.casefold()
        return
    pending = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        elif value is not None:
            yield value.casefold() if isinstance(value, str) else json.dumps(value).casefold()


def _values_contain(cell: Any, needles: tuple[str, ...]) -> int | None:  # noqa: ANN401 -- see _fold
    """``contains`` on ``details``: a needle in any one value (docs/mcp/02-query-contract.md「detailsの値への部分一致」, ADR-0265)."""
    if cell is None:
        return None
    return int(any(needle in text for text in _value_texts(str(cell)) for needle in needles))


def contains_holds(column: str, cell: str, needle: str) -> bool:
    """Whether ``where``'s ``contains`` of ``needle`` on ``column`` returns a row whose cell is ``cell``."""
    matched = _values_contain if column == "details" else _contains
    return bool(matched(cell, (needle.casefold(),)))


@lru_cache(maxsize=8)
def _unpacked(packed: str) -> tuple[str, ...]:
    """The strings of a text match, which SQL carries as one JSON parameter: one per string would run out of SQLite's parameters."""
    return tuple(json.loads(packed))


def open_store(path: Path) -> sqlite3.Connection:
    """Open a store read-only, with the functions the case-insensitive comparisons use.

    The comparisons are done in Python rather than with ``COLLATE NOCASE`` because that collation
    folds ASCII only, and the contract says case does not matter (docs/mcp/02-query-contract.md「共通契約」).
    """
    # The path is percent-encoded into the URI: an identifier containing ``%`` or ``#`` is a valid case,
    # host or artifact name, and interpolated raw it would open another store (or none, and create one).
    conn = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    conn.create_function("atoami_fold", 1, _fold, deterministic=True)
    conn.create_function("atoami_text_of_hex", 1, lambda digits: bytes.fromhex(digits).decode("utf-8"), deterministic=True)
    conn.create_function("atoami_prefix", 2, lambda value, packed: _starts_with(value, _unpacked(packed)), deterministic=True)
    conn.create_function("atoami_contains", 2, lambda value, packed: _contains(value, _unpacked(packed)), deterministic=True)
    conn.create_function("atoami_values_contain", 2, lambda value, packed: _values_contain(value, _unpacked(packed)), deterministic=True)
    return conn


#: SQLite's message for a column the statement names and the table lacks (``no such column: p."main_name"``).
_MISSING_COLUMN = re.compile(r'no such column: (?:\w+\.)?"?(?P<column>\w+)"?')


def _raise_if_full(exc: BaseException, path: Path, *, spill: bool) -> None:
    """Raise the resource failure when ``exc`` is a full disk at the store ``path`` belongs to (docs/mcp/03-error-model.md「資源」)."""
    failure = disk_full_failure(exc, path.parent, spill=spill)
    if failure is not None:
        raise failure from exc


@contextmanager
def _scan(path: Path) -> Iterator[sqlite3.Connection]:
    """Open a store for one statement, answering a full disk at the store's own coordinates.

    The two phases are told apart because SQLite's ``SQLITE_FULL`` has no file name (ADR-0214). Opening the store and its first
    read -- which creates the ``-shm`` of a WAL store -- write beside the store: ``case``. The statement itself writes only SQLite's
    temporary B-tree, which ``temp_store = FILE`` puts in the temporary directory: ``temp``. Anything else keeps propagating.
    """
    try:
        conn = open_store(path)
        try:
            conn.execute("PRAGMA user_version").fetchone()
            conn.execute("PRAGMA temp_store = FILE")
        except BaseException:
            conn.close()
            raise
    except (sqlite3.Error, OSError) as exc:
        _raise_if_full(exc, path, spill=False)
        raise
    try:
        with closing(conn):
            yield conn
    except (sqlite3.Error, OSError) as exc:
        _raise_if_full(exc, path, spill=True)
        if isinstance(exc, sqlite3.OperationalError) and (missing := _MISSING_COLUMN.search(str(exc))) is not None:
            # A column of the Capability's profile that this store does not have: it was written before the column existed (ADR-0250).
            raise store_outdated(missing["column"], path) from exc
        raise


# --- shape of a Capability's tables ------------------------------------------------------


def from_clause(capability: str) -> str:
    """``records`` alone for a flat Capability; for a pattern-B one the parent with its children, outer.

    A parent without a child is a row with no time, and it is returned once with the child columns ``NULL``
    (docs/mcp/02-query-contract.md「パターンBの読み取り」, ADR-0082).
    """
    if capability in PATTERN_B_CAPABILITIES:
        spec = CHILD_TABLE_SPECS[capability]
        return f"{spec.parent_table} AS p LEFT JOIN records AS r ON r.{spec.link_column} = p.id"
    return "records AS r"


def column_expr(capability: str, name: str) -> str:
    """The SQL expression of a profile field or order-key name (``p.id`` / ``r.id`` pass through)."""
    if "." in name:
        return name
    if capability in PATTERN_B_CAPABILITIES and name not in child_record_fields(capability):
        return f'p."{name}"'
    return f'r."{name}"'


def time_column(capability: str) -> str | None:
    """The column ``from`` / ``to`` and ``order=time`` act on: the indexed ``*_unix_ms`` twin when there is one."""
    time_field = query_profile(capability).time_field
    return time_field[-1] if time_field else None


def ordering_time_expr(capability: str) -> str | None:
    """The SQL expression a time order sorts by, or ``None`` for a Capability with no time axis.

    It is the indexed ``*_unix_ms`` twin of the Capability's time, so a keyset page is a range scan of the store's
    time index and the rows of different Capabilities compare as epoch milliseconds.
    """
    time_field = query_profile(capability).time_field
    return column_expr(capability, time_field[-1]) if time_field else None


def _capability_term(capability: str, *, desc: bool, nulls_first: bool) -> Term:
    """A term whose value is the Capability's own name, so a read that spans Capabilities orders by it first.

    The name is inlined as a SQL literal rather than bound, because the keyset predicate and ``ORDER BY`` are
    built from term expressions; it can only be a Capability name, which is checked here.
    """
    if not re.fullmatch(r"[a-z_]+", capability):
        msg = f"not a Capability name: {capability!r}"
        raise ValueError(msg)
    return Term(f"'{capability}'", desc=desc, nulls_first=nulls_first)


def order_terms(capability: str, order: str, *, label_capability: bool = False) -> list[Term]:
    """The total order for ``order`` (docs/mcp/02-query-contract.md「順序の選択」).

    ``time`` puts a missing time last; ``time_desc`` is its exact reverse, so a missing time comes
    first and every following key runs downward too ("同上を降順").

    ``label_capability`` is for ``query_by_intent``, whose rows come from several Capabilities: the
    Capability name is put at the head of the total key (after the time, for the time orders), where it
    separates rows whose own keys are not comparable (docs/mcp/02-query-contract.md「ソート契約」).
    """
    keys = [column_expr(capability, name) for name in order_key(capability)]
    if order == "provenance":
        terms = [Term(expr, desc=False, nulls_first=True) for expr in keys]
        return [_capability_term(capability, desc=False, nulls_first=True), *terms] if label_capability else terms
    # A Capability with no time axis (only a read that spans Capabilities can reach here) has no time: NULL, which
    # sorts last ascending and first descending, never "oldest".
    time_expr = ordering_time_expr(capability) or "NULL"
    if order == "time":
        head = [Term(time_expr, desc=False, nulls_first=False)]
        rest = [Term(expr, desc=False, nulls_first=True) for expr in keys]
        label = [_capability_term(capability, desc=False, nulls_first=True)] if label_capability else []
    else:
        head = [Term(time_expr, desc=True, nulls_first=True)]
        rest = [Term(expr, desc=True, nulls_first=False) for expr in keys]
        label = [_capability_term(capability, desc=True, nulls_first=False)] if label_capability else []
    return [*head, *label, *rest]


def sort_key(order: str, key: Sequence[Any]) -> tuple[Any, ...]:
    """A Python-comparable key that sorts rows the way the SQL ``ORDER BY`` of :func:`order_terms` does.

    Always the *ascending* key: ``time_desc`` is merged with ``reverse=True``, which is exactly the
    order its SQL produces.
    """
    mapped: list[Any] = []
    for index, value in enumerate(key):
        time_term = order != "provenance" and index == 0
        if value is None:
            mapped.append((1,) if time_term else (0,))
        else:
            mapped.append((0, value) if time_term else (1, value))
    return tuple(mapped)


# --- predicates ------------------------------------------------------------------------------


_SURROGATE = re.compile("[\ud800-\udfff]")


def _beyond_sqlite(value: Any) -> bool:  # noqa: ANN401 -- an operand of a comparison or a member of in / not_in
    return isinstance(value, int) and not -(2**63) <= value < 2**63


_COMPARISONS = {"eq": "=", "ne": "!=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}


def compile_condition(expr: str, condition: Condition) -> tuple[str, list[Any]]:
    """The SQL for ``condition`` on ``expr``, and its parameters.

    ``ne``, ``not_in``, ``not_prefix`` and ``not_contains`` do not match a ``NULL`` (three-valued logic as written): "observed as
    something else" and "not observed" are different facts and are never merged (docs/mcp/08).
    """
    operator, value = condition.operator, condition.value
    fold = condition.text and operator in {"eq", "ne", "in", "not_in", "prefix", "contains"}
    left = f"atoami_fold({expr})" if fold else expr
    if operator in _COMPARISONS:
        if _beyond_sqlite(value):
            # SQLite cannot bind it, and every stored integer is on one side of it, so the answer is the same for all that are not NULL (ADR-0222).
            holds = _COMPARES[operator](0, value)
            return f"{expr} IS NOT NULL" if holds else "0", []
        operand = value.casefold() if fold and isinstance(value, str) else value
        return f"{left} {_COMPARISONS[operator]} ?", [operand]
    if operator in {"in", "not_in"}:
        # An integer outside SQLite's 64 bits equals no stored one, and json_each would read it as a REAL near the limit, which does.
        members = [item.casefold() if fold and isinstance(item, str) else item for item in value if not _beyond_sqlite(item)]
        # The members are one JSON parameter: one each would run out of SQLite's parameters. The column's index stays usable.
        test = f"{left} IN (SELECT value FROM json_each(?))"  # noqa: S608 -- the column is the profile's, the values are bound
        parameters = [json.dumps(members)]
        # An older SQLite (3.43.1, for one) cuts a string read out of JSON at a NUL, so a member holding one travels as hexadecimal.
        if with_nul := [item for item in members if isinstance(item, str) and "\x00" in item]:
            parameters = [json.dumps([item for item in members if not (isinstance(item, str) and "\x00" in item)])]
            # One with an unpaired surrogate is no UTF-8 text, so it equals no stored value and is left out, never rewritten.
            parameters.append(json.dumps([item.encode("utf-8").hex() for item in with_nul if not _SURROGATE.search(item)]))
            test = f"({test} OR {left} IN (SELECT atoami_text_of_hex(value) FROM json_each(?)))"  # noqa: S608 -- as above
        # Explicit about NULL: with no member left, NULL NOT IN () is true.
        return f"({expr} IS NOT NULL AND NOT {test})" if operator == "not_in" else test, parameters
    if operator in {"prefix", "contains", "not_prefix", "not_contains"}:
        # ``details`` is JSON: its values are matched one by one, never its keys.
        function = "values_contain" if condition.field == "details" else operator.removeprefix("not_")
        test = f"atoami_{function}({expr}, ?)"
        # Explicit about NULL: a null value is "not observed", so it matches neither the text test nor its negation.
        sql = f"({expr} IS NOT NULL AND NOT {test})" if operator.startswith("not_") else test
        return sql, [json.dumps(value)]
    if operator in {"is_null", "is_not_null"}:
        return f"{expr} IS {'' if operator == 'is_null' else 'NOT '}NULL", []
    msg = f"unsupported operator {operator!r}"
    raise ValueError(msg)


_FOLDED_OPERATORS = frozenset({"eq", "ne", "in", "not_in", "prefix", "not_prefix", "contains", "not_contains"})


def binding_of(conditions: Sequence[Condition]) -> list[list[Any]]:
    """What a cursor binds of a ``where``: each condition as ``[field, operator, value]``, with the spellings that select the same rows made one.

    A text value is case-folded (the comparison ignores case), the members of a list (``in`` / ``not_in`` and the text matches)
    are sorted, and the conditions are in a fixed order, so a ``where`` written in another order or with another case still
    matches the cursor it was issued with.
    """
    entries = []
    for condition in conditions:
        value = condition.value
        fold = condition.text and condition.operator in _FOLDED_OPERATORS
        if isinstance(value, list | tuple):
            members = [_fold(item) if fold else item for item in value]
            value = sorted(members, key=repr)
            # One string and a one-item array are one condition, bound as the string.
            if len(value) == 1 and condition.operator not in {"in", "not_in"}:
                value = value[0]
        elif fold:
            value = _fold(value)
        entries.append([condition.field, condition.operator, value])
    return sorted(entries, key=repr)


def row_matcher(conditions: Sequence[Condition]) -> Callable[[Mapping[str, Any]], bool]:
    """A test of whether a row (a dict of column values) satisfies every condition: :func:`compile_condition`'s rules, applied to a row.

    For the result rows of an ad-hoc job, which are not in a store. A missing value never matches a comparison, a membership
    test or a text match, so ``ne``, ``not_in`` and the negated text matches skip it too; only ``is_null`` and ``is_not_null`` look at it.
    """
    # The members of in / not_in become a set once, not once per row: a result and a list can both be long.
    prepared = [
        replace(condition, value=frozenset(_fold(item) if condition.text else item for item in condition.value))
        if condition.operator in {"in", "not_in"}
        else condition
        for condition in conditions
    ]
    return lambda row: all(_condition_holds(row.get(condition.field), condition) for condition in prepared)


def _condition_holds(value: Any, condition: Condition) -> bool:  # noqa: ANN401 -- a stored value is whatever the column holds
    operator = condition.operator
    if operator in {"is_null", "is_not_null"}:
        return (value is None) == (operator == "is_null")
    if value is None:
        return False
    fold = condition.text and operator in {"eq", "ne", "in", "not_in", "prefix", "contains"}
    left = _fold(value) if fold else value
    operand = condition.value
    try:
        if operator in {"in", "not_in"}:
            # A list or an object in a column equals no member, and cannot be looked up in a set.
            result = isinstance(left, Hashable) and left in operand
            return result == (operator == "in")
        if operator in {"prefix", "contains", "not_prefix", "not_contains"}:
            matcher = _starts_with if operator.endswith("prefix") else _contains
            # Any of the strings matches, and a negation matches when none does.
            return bool(matcher(value, operand)) != operator.startswith("not_")
        return _COMPARES[operator](left, _fold(operand) if fold else operand)
    except TypeError:
        return False  # a value of another type than the operand is no match, as it is none in SQL


_COMPARES = {
    "eq": operator_module.eq,
    "ne": operator_module.ne,
    "lt": operator_module.lt,
    "lte": operator_module.le,
    "gt": operator_module.gt,
    "gte": operator_module.ge,
}


def _after(term: Term, position: Any) -> tuple[str, list[Any]]:  # noqa: ANN401 -- a position value is whatever the column stores
    """The predicate "this term sorts strictly after ``position``", where ``NULL`` sorts as ``term`` says."""
    expr = term.expr
    comparator = "<" if term.desc else ">"
    if position is None:
        # Everything non-null is after a null when nulls sort first; nothing is when they sort last.
        return (f"{expr} IS NOT NULL", []) if term.nulls_first else ("0", [])
    if term.nulls_first:
        return f"{expr} {comparator} ?", [position]
    return f"({expr} {comparator} ? OR {expr} IS NULL)", [position]


def after_position(terms: Sequence[Term], position: Sequence[Any]) -> tuple[str, list[Any]]:
    """The keyset predicate: rows strictly after ``position`` in the order ``terms`` define.

    With every term ascending, nulls-first and no ``NULL`` in the position, a row-value comparison
    is exact and lets SQLite resume from an index. Anything else is the null-aware expansion:
    for each term, "equal on every term before it, and after on this one".
    """
    if all(not term.desc and term.nulls_first for term in terms) and all(value is not None for value in position):
        return f"({', '.join(term.expr for term in terms)}) > ({', '.join('?' for _ in terms)})", list(position)
    alternatives: list[str] = []
    params: list[Any] = []
    for index, term in enumerate(terms):
        parts = [f"{terms[earlier].expr} IS ?" for earlier in range(index)]
        params.extend(position[earlier] for earlier in range(index))
        after_sql, after_params = _after(term, position[index])
        parts.append(after_sql)
        params.extend(after_params)
        alternatives.append(f"({' AND '.join(parts)})")
    return f"({' OR '.join(alternatives)})", params


def _order_by(terms: Sequence[Term]) -> str:
    return ", ".join(f"{term.expr} {'DESC' if term.desc else 'ASC'} NULLS {'FIRST' if term.nulls_first else 'LAST'}" for term in terms)


# --- reading one store -----------------------------------------------------------------------


_INT_MIN, _INT_MAX = -(2**63), 2**63 - 1
_PLAIN_COLUMN = re.compile(r'^[pr]\."[A-Za-z_]+"$')


def _time_presence(term: Term, *, present: bool) -> tuple[str, list[Any]]:
    """The predicate for "the row has a time" (or has none) on the time term.

    ``IS NOT NULL`` says the same as an unbounded range, but SQLite does not read it as one: given a time order
    without a bound on the time column it scans the table and sorts everything, while a bound it can see lets it
    walk the time index and sort only ties (docs/mcp/02-query-contract.md「複数ストアの併合」). So on a plain column
    "has a time" is written as the widest range the column's type allows, in the direction the order runs.
    A computed expression (the epoch of a text time, used across Capabilities) has no index to walk and keeps
    ``IS NOT NULL``.
    """
    if not present:
        return f"{term.expr} IS NULL", []
    if not _PLAIN_COLUMN.fullmatch(term.expr):
        return f"{term.expr} IS NOT NULL", []
    integer = term.expr.endswith('_unix_ms"')
    if term.desc:
        return f"{term.expr} <= ?", [_INT_MAX if integer else "\U0010ffff"]
    return f"{term.expr} >= ?", [_INT_MIN if integer else ""]


def _chain(terms: Sequence[Term], position: Sequence[Any], compared: int | None) -> tuple[list[str], list[Any]]:
    """The keyset predicate over ``terms`` (only the first ``compared`` of them, if given), as ``(where parts, params)``."""
    used = list(terms) if compared is None else list(terms)[:compared]
    sql, params = after_position(used, list(position)[: len(used)])
    return [sql], params


def _passes(
    capability: str, order: str, terms: Sequence[Term], position: Sequence[Any] | None, resume_terms: int | None
) -> list[tuple[list[str], list[Any], Sequence[Term]]]:
    """The statements that read one store in output order: ``(extra WHERE parts, their params, the ORDER BY terms)``.

    Without a time axis (or in provenance order) one statement carries the whole keyset predicate. A time order
    reads the rows that have a time and the rows that do not in separate statements, in the order the contract
    gives (missing times last for ``time``, first for ``time_desc``): one ``ORDER BY ... NULLS LAST`` would make
    SQLite sort every row instead of walking the time index (docs/mcp/02-query-contract.md「複数ストアの併合」).
    A position already inside one set skips the sets before it and leaves the sets after it unrestricted.

    Within the rows that have a time, a continuation is read as two statements. The rows tied with the position on
    time are read first, by equality, with the null-aware keyset predicate over the remaining keys; that predicate
    is an OR of cases which SQLite cannot walk an index with, but it only ever meets the ties. The rows strictly
    after (before, descending) the time are then a plain range of the time column, which it does walk, sorting
    only the rows that share a time. Putting both in one ``OR`` made it sort everything that remained.
    """
    if order == "provenance" or time_column(capability) is None:
        if position is None:
            return [([], [], terms)]
        where, params = _chain(terms, position, resume_terms)
        return [(where, params, terms)]

    sequence = [True, False] if order == "time_desc" else [False, True]
    position_in_null = position is not None and position[0] is None
    start = sequence.index(position_in_null) if position is not None else 0
    passes: list[tuple[list[str], list[Any], Sequence[Term]]] = []
    for null_phase in sequence[start:]:
        resume = position if position is not None and null_phase == position_in_null else None
        if null_phase:
            where = [f"{terms[0].expr} IS NULL"]
            params = []
            if resume is not None:
                after_where, after_params = _chain(terms[1:], list(resume)[1:], None if resume_terms is None else resume_terms - 1)
                where, params = [*where, *after_where], after_params
            passes.append((where, params, terms[1:]))
        elif resume is None:
            presence_sql, presence_params = _time_presence(terms[0], present=True)
            passes.append(([presence_sql], presence_params, terms))
        else:
            time_term = terms[0]
            rest = terms[1:]
            if rest:
                tie_where, tie_params = _chain(rest, list(resume)[1:], None if resume_terms is None else resume_terms - 1)
                passes.append(([f"{time_term.expr} = ?", *tie_where], [resume[0], *tie_params], rest))
            passes.append(([f"{time_term.expr} {'<' if time_term.desc else '>'} ?"], [resume[0]], terms))
    return passes


def read_store(  # noqa: PLR0913 -- one statement is fully described by these
    path: Path,
    capability: str,
    *,
    fields: Sequence[str],
    conditions: Sequence[tuple[str, list[Any]]],
    order: str,
    position: Sequence[Any] | None,
    limit: int,
    label_capability: bool = False,
    resume_terms: int | None = None,
    optional: Collection[str] = (),
) -> list[Row]:
    """Read up to ``limit`` rows of one store, in order, strictly after ``position``.

    ``conditions`` are already compiled ``(sql, params)`` pairs. ``fields`` are the profile fields to
    return; the order-key values are read alongside so the caller can place the row and, for the
    last one, build the next cursor. A name in ``optional`` that the store has no column for is left out of its rows' values.
    """
    terms = order_terms(capability, order, label_capability=label_capability)
    rows: list[Row] = []
    with _scan(path) as conn:
        if optional:
            absent = set(optional) - _store_columns(conn, capability)
            fields = [name for name in fields if name not in absent]
        selected = [f"{column_expr(capability, name)} AS f{index}" for index, name in enumerate(fields)]
        selected += [f"{term.expr} AS k{index}" for index, term in enumerate(terms)]
        for extra_where, extra_params, pass_terms in _passes(capability, order, terms, position, resume_terms):
            if len(rows) >= limit:
                break
            where = [sql for sql, _ in conditions]
            params = [value for _, values in conditions for value in values]
            where.extend(extra_where)
            params.extend(extra_params)
            sql = (
                f"SELECT {', '.join(selected)} FROM {from_clause(capability)} "  # noqa: S608 -- identifiers come from the Capability profile, values are parameters
                f"{'WHERE ' + ' AND '.join(where) + ' ' if where else ''}"
                f"ORDER BY {_order_by(pass_terms)} LIMIT ?"
            )
            for raw in conn.execute(sql, [*params, limit - len(rows)]).fetchall():
                values = {name: raw[index] for index, name in enumerate(fields)}
                key = [raw[len(fields) + index] for index in range(len(terms))]
                rows.append(Row(values, key))
    return rows


def _store_columns(conn: sqlite3.Connection, capability: str) -> set[str]:
    """The names of the columns the tables a read of ``capability`` selects from have in this store."""
    tables = ["records", CHILD_TABLE_SPECS[capability].parent_table] if capability in PATTERN_B_CAPABILITIES else ["records"]
    return {row[0] for table in tables for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,)).fetchall()}


def count_store(path: Path, capability: str, *, conditions: Sequence[tuple[str, list[Any]]], by_category: bool) -> list[tuple[str, str | None, int]]:
    """``(source, category, count)`` groups of one store; ``category`` is ``None`` unless asked for."""
    source = column_expr(capability, "_source")
    category = column_expr(capability, "category") if by_category else "NULL"
    where = " AND ".join(sql for sql, _ in conditions)
    params = [value for _, values in conditions for value in values]
    sql = (
        f"SELECT {source}, {category}, COUNT(*) FROM {from_clause(capability)} {'WHERE ' + where + ' ' if where else ''}GROUP BY {source}, {category}"  # noqa: S608 -- see read_store
    )
    with _scan(path) as conn:
        return [(str(row[0]), row[1], int(row[2])) for row in conn.execute(sql, params).fetchall()]


def store_holds_rows(path: Path, capability: str, sources: Sequence[str] | None) -> bool:
    """Whether the store holds a row of ``sources`` (``None``: of any source), whatever the query's conditions.

    For a pattern-B Capability the parent rows are what a read returns at least once, so they are what is looked for.
    """
    table = CHILD_TABLE_SPECS[capability].parent_table if capability in PATTERN_B_CAPABILITIES else "records"
    where = f" WHERE _source IN ({', '.join('?' for _ in sources)})" if sources is not None else ""
    with _scan(path) as conn:
        return bool(conn.execute(f"SELECT EXISTS (SELECT 1 FROM {table}{where})", list(sources or [])).fetchone()[0])  # noqa: S608 -- the table comes from the schema, values are parameters


@dataclass(frozen=True, slots=True)
class GroupRow:
    """One ``(group, source)`` aggregate of one store."""

    group: tuple[Any, ...]
    source: str
    count: int
    first_seen: str | None
    last_seen: str | None


def aggregate_store(
    path: Path,
    capability: str,
    *,
    group_fields: Sequence[str],
    conditions: Sequence[tuple[str, list[Any]]],
    time_field: str | None,
) -> Generator[GroupRow]:
    """``GROUP BY`` the requested axes (and ``_source``, which the caller folds back into a per-source breakdown), one row at a time.

    ``NULL`` is one group, as ``GROUP BY`` makes it (docs/mcp/07-tool-catalog.md); the first and last time are
    the minimum and maximum of the Capability's time column (``NULL`` when it has none). SQLite keeps the groups in
    a temporary B-tree whose size follows the matched rows, so the temporary store is a file and not memory
    (docs/mcp/02-query-contract.md「複数ストアの併合」). The rows are *yielded*, not fetched together: the caller
    can stop the moment the group cap is passed, and what the server holds in Python never exceeds it
    (ADR-0026). Closing the generator closes the connection.
    """
    groups = [column_expr(capability, name) for name in group_fields]
    source = column_expr(capability, "_source")
    time_expr = column_expr(capability, time_field) if time_field else "NULL"
    where = " AND ".join(sql for sql, _ in conditions)
    params = [value for _, values in conditions for value in values]
    keys = ", ".join([*groups, source])
    sql = (
        f"SELECT {', '.join([*groups, source])}, COUNT(*), MIN({time_expr}), MAX({time_expr}) "  # noqa: S608 -- see read_store
        f"FROM {from_clause(capability)} {'WHERE ' + where + ' ' if where else ''}GROUP BY {keys}"
    )
    with _scan(path) as conn:
        width = len(groups)
        for row in conn.execute(sql, params):
            yield GroupRow(tuple(row[:width]), str(row[width]), int(row[width + 1]), row[width + 2], row[width + 3])


def merge_page(streams: Sequence[list[Row]], *, order: str, limit: int) -> list[Row]:
    """Merge per-store rows (each already ordered) into the first ``limit + 1`` rows of the total order.

    ``limit + 1`` because the extra row is what says there is a next page; each store was read to the
    same bound, so no row that belongs among the first ``limit + 1`` can be missing.
    """
    merged: Iterator[Row] = heapq.merge(*streams, key=lambda row: sort_key(order, row.key), reverse=order == "time_desc")
    return list(islice(merged, limit + 1))


def decode_json(value: Any) -> Any:  # noqa: ANN401 -- a stored JSON cell is text or NULL
    """A JSON column's cell as the value it encodes; text that is not JSON is returned as it was stored."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value
