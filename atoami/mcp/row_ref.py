# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``_ref``: the opaque string that names one row of the normalized store (docs/mcp/02-query-contract.md, the section on `_ref`; ADR-0201).

It is delimited plain text, ``r2:<case>/<host>/<artifact>/<capability>/<source>/<row id>/<child id or ->/<generation>``,
because base64 costs many more tokens than the same components written out. ``<source>`` is the class name of a runner the
capability declares (``RECmdRunner``) and the full name of any other source (ADR-0204). Like a cursor it is unsigned: the server has no
authentication to protect, and an edited ``_ref`` names either a row the caller could have asked for or none. Resolving one
compares its generation with the store's now, so a ``_ref`` taken before a reanalysis is refused instead of pointing at
whatever row has that ``id`` today.

``/`` cannot occur in a case, host or artifact identifier (each names one directory) nor in a Capability name, so those need
no escaping. ``_source`` is a text the runner stored, so every component is percent-encoded for ``%`` and ``/`` alone.
Decoding accepts only the text :func:`encode_row_ref` writes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from atoami.mcp.errors import ToolFailure
from atoami.mcp.query_profile import SOURCE_COVERAGE
from atoami.runners.schema import PATTERN_B_CAPABILITIES

if TYPE_CHECKING:
    from collections.abc import Iterable

    from atoami.mcp.record_sql import Row

#: The prefix names the format, so a later one can be told apart.
_PREFIX = "r2:"
_FIELDS = 8
_NO_CHILD = "-"
_NUMBER = re.compile(r"0|[1-9][0-9]{0,18}")
#: The largest row id a store holds (a SQLite INTEGER PRIMARY KEY); a larger number names no row and cannot be bound in a query.
_MAX_ID = 2**63 - 1

#: The key of the item in a returned row.
REF_KEY = "_ref"


def class_names_of(declared: Iterable[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """``(capability, class name)`` to the full source, for the declared ``(capability, source)`` pairs.

    A class name stands for one runner, so two different sources with the same class name are refused here, where the table is built.
    """
    owners: dict[str, str] = {}
    names: dict[tuple[str, str], str] = {}
    for capability, source in declared:
        name = source.rsplit(".", 1)[-1]
        if owners.setdefault(name, source) != source:
            msg = f"the declared sources {owners[name]!r} and {source!r} share the class name {name!r}; a _ref names a source by it"
            raise ValueError(msg)
        names[(capability, name)] = source
    return names


_CLASS_NAMES = class_names_of(SOURCE_COVERAGE)


@dataclass(frozen=True, slots=True)
class RowRef:
    """What a ``_ref`` names: the row's place in the case, and the generation of its store when it was read."""

    case_id: str
    host_id: str
    artifact_id: str
    capability: str
    source: str
    row_id: int
    #: The child's ``records.id`` for a pattern-B Capability, whose row is a parent with one of its children; ``None`` for a parent with no child.
    child_id: int | None
    generation: str


def parts_of(ref: RowRef) -> dict[str, Any]:
    """The reference as the records keep it: its parts, so a reader sees which row of which store without decoding a string."""
    return {
        "case_id": ref.case_id,
        "host_id": ref.host_id,
        "artifact_id": ref.artifact_id,
        "capability": ref.capability,
        "source": ref.source,
        "row_id": ref.row_id,
        "child_id": ref.child_id,
        "generation": ref.generation,
    }


def id_fields(capability: str) -> list[str]:
    """The columns a read selects, beyond the published ones, to say which row each result is."""
    return ["p.id", "r.id"] if capability in PATTERN_B_CAPABILITIES else ["r.id"]


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("/", "%2F")


def _unescape(text: str) -> str:
    return text.replace("%2F", "/").replace("%25", "%")


def _source_item(ref: RowRef) -> str:
    """The class name of a declared source, the full name of any other."""
    return ref.source.rsplit(".", 1)[-1] if (ref.capability, ref.source) in SOURCE_COVERAGE else ref.source


def encode_row_ref(ref: RowRef) -> str:
    parts = [
        ref.case_id,
        ref.host_id,
        ref.artifact_id,
        ref.capability,
        _source_item(ref),
        str(ref.row_id),
        _NO_CHILD if ref.child_id is None else str(ref.child_id),
    ]
    return _PREFIX + "/".join([*(_escape(part) for part in parts[:5]), *parts[5:], _escape(ref.generation)])


def ref_of_row(*, case_id: str, capability: str, row: Row, generation: str) -> RowRef:
    """The reference of ``row``, which was read with :func:`id_fields` among its columns."""
    if capability in PATTERN_B_CAPABILITIES:
        row_id, child_id = row.values["p.id"], row.values["r.id"]
    else:
        row_id, child_id = row.values["r.id"], None
    return RowRef(
        case_id=case_id,
        host_id=row.values["_host_id"],
        artifact_id=row.values["_artifact_id"],
        capability=capability,
        source=row.values["_source"],
        row_id=row_id,
        child_id=child_id,
        generation=generation,
    )


def with_ref(record: dict[str, Any], ref: RowRef) -> dict[str, Any]:
    """``record`` with ``_ref`` placed after ``_source``, where the provenance ends. Added after the values are cut, so it is never cut."""
    shaped: dict[str, Any] = {}
    for name, value in record.items():
        shaped[name] = value
        if name == "_source":
            shaped[REF_KEY] = encode_row_ref(ref)
    return shaped


def undecodable(message: str) -> ToolFailure:
    return ToolFailure(error_code="E_ADHOC_REF_INVALID", message=message, details={"reason": "undecodable"})


def _is_id(text: str) -> bool:
    return _NUMBER.fullmatch(text) is not None and int(text) <= _MAX_ID


def decode_row_ref(text: str) -> RowRef:
    """The parts of a ``_ref``; ``E_ADHOC_REF_INVALID`` (``undecodable``) for anything that is not exactly what :func:`encode_row_ref` writes.

    A source item without a ``.`` is a class name, which the capability must declare (``not_found`` otherwise); one with a ``.`` is the source.
    """
    problem = "the _ref is not one this server returned; query again and copy the row's _ref as it is"
    fields = text.removeprefix(_PREFIX).split("/")
    child = fields[6] if len(fields) == _FIELDS else ""
    if not text.startswith(_PREFIX) or len(fields) != _FIELDS or not _is_id(fields[5]) or not (child == _NO_CHILD or _is_id(child)):
        raise undecodable(problem)
    # The canonical spelling of each component first, so a malformed escape is never read as an unknown class name.
    if any(_escape(_unescape(field)) != field for field in (*fields[:5], fields[7])):
        raise undecodable(problem)
    case_id, host_id, artifact_id, capability, source = (_unescape(field) for field in fields[:5])
    if "." not in source:
        if (capability, source) not in _CLASS_NAMES:
            raise ToolFailure(
                error_code="E_ADHOC_REF_INVALID",
                message="the _ref names a source its capability does not declare; query again and copy the row's _ref as it is",
                details={"reason": "not_found"},
            )
        source = _CLASS_NAMES[(capability, source)]
    ref = RowRef(case_id, host_id, artifact_id, capability, source, int(fields[5]), None if child == _NO_CHILD else int(child), _unescape(fields[7]))
    # The canonical spelling only: an escape the encoder never writes (``%41``, a lowercase ``%2f``) would name the same row twice.
    if encode_row_ref(ref) != text:
        raise undecodable(problem)
    return ref
