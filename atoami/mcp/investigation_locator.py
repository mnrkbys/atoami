# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Where a cited observation lives, per tool, and the call that reopens it (ADR-0260).

An observation says which tool produced what it cites and keeps a ``locator`` for the place in that tool's result. The
locator is a validated shape, one per tool (docs/mcp/07-tool-catalog.md「`record_investigation`」「locator」), so a later
conversation can turn it back into the call that reads the same place again: :func:`reopen_call`. The server checks the shape;
it does not run the call (a place that has since been removed is found out when the call is made).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from mcp.shared.exceptions import MCPError

from atoami.mcp.adhoc_registry import check_arguments as registry_check
from atoami.mcp.adhoc_result import check_arguments as adhoc_result_check
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_files import check_arguments as list_files_check
from atoami.mcp.evidence_read import check_arguments as read_file_check
from atoami.mcp.memory_region_coverage import check_arguments as memory_check
from atoami.mcp.query_profile import SOURCE_COVERAGE, identifying_columns, key_columns, query_profile
from atoami.mcp.query_records import parse_where
from atoami.mcp.row_ref import class_names_of, decode_row_ref
from atoami.mcp.search_strings import check_arguments as search_check
from atoami.mcp.summarize_records import check_arguments as summarize_check
from atoami.mcp.tools import check_input_schema, check_known_parameters, check_where_size

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.mcp.context import McpContext
    from atoami.mcp.query_profile import CapabilityQueryProfile
    from atoami.mcp.row_ref import RowRef

#: Which kinds of locator each tool's observations may carry.
TOOL_KINDS: dict[str, tuple[str, ...]] = {
    "query_records": ("row",),
    "query_by_intent": ("row",),
    "summarize_records": ("group",),
    "get_adhoc_result": ("adhoc_row",),
    "read_evidence_file": ("call",),
    "search_strings": ("hit",),
    "query_registry_adhoc": ("call",),
    "list_memory_region_coverage": ("memory_region",),
    "list_evidence_files": ("evidence_entry",),
}

#: Each kind's fields: required, then optional.
KIND_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "row": (("kind", "capability", "source", "where", "ref"), ("field", "pointer")),
    "group": (("kind", "group"), ()),
    "adhoc_row": (("kind", "row"), ("field", "pointer")),
    "hit": (("kind", "path", "offset"), ("artifact_id", "line", "encoding", "offset_space", "store_id")),
    "call": (("kind",), ()),
    "memory_region": (("kind", "region_id"), ()),
    "evidence_entry": (("kind", "path"), ()),
}

_CLASS_NAMES = class_names_of(SOURCE_COVERAGE)
_OPERATION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REGION_ID = re.compile(r"^(?P<artifact>[^:]+):(?P<pid>[0-9]{1,10}):(?P<start>0x[0-9a-fA-F]{1,16})$")
_ENCODINGS = ("text", "hex", "hexdump")
_PATH_LIMIT = 1024
_MAX_RANGE = 2**31
_ADHOC_OPERATORS = ("eq", "ne", "in", "not_in", "prefix", "not_prefix", "contains", "not_contains", "is_null", "is_not_null")


def _invalid(*, message: str, **details: Any) -> ToolFailure:  # noqa: ANN401 -- details are whatever lets the caller correct the call
    return ToolFailure(error_code="E_RECORD_INVALID", message=message, details={"field": "locator", **details})


def _text(locator: dict[str, Any], name: str, *, limit: int = _PATH_LIMIT, empty: bool = False) -> str:
    value = locator.get(name)
    if not isinstance(value, str) or (not empty and not value) or len(value) > limit:
        raise _invalid(
            message=f"locator.{name} must be a string of 1 to {limit} characters" if not empty else f"locator.{name} must be a string",
            locator_field=name,
        )
    return value


def _integer(locator: dict[str, Any], name: str, *, minimum: int, maximum: int = 2**63 - 1) -> int:
    value = locator.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise _invalid(message=f"locator.{name} must be an integer from {minimum} to {maximum}", locator_field=name)
    return value


def _relative_path(locator: dict[str, Any], name: str, *, empty: bool = False) -> str:
    path = _text(locator, name, empty=empty)
    parts = path.split("/")
    if "\x00" in path or path.startswith(("/", "\\")) or ".." in parts or re.match(r"^[A-Za-z]:", path):
        raise _invalid(message=f"locator.{name} must be a path inside the artifact (relative, with no '..' part)", locator_field=name)
    return path


def _where_operators(where: dict[str, Any]) -> dict[str, set[str]]:
    operators: dict[str, set[str]] = {}
    for column, spec in where.items():
        if isinstance(spec, dict):
            operators[column] = set(spec)
        else:
            operators[column] = {"in" if isinstance(spec, list) else "eq"}
    return operators


def _store_where(profile: CapabilityQueryProfile, capability: str, where: Any, *, single_row: bool) -> dict[str, Any]:  # noqa: ANN401 -- the caller's JSON
    """A ``where`` the query tools accept; for one row of a normalized store it must also name the whole unique key."""
    if not isinstance(where, dict) or (single_row and not where):
        raise _invalid(message="locator.where must be a non-empty object of conditions", locator_field="where")
    try:
        parse_where(profile, where)
    except ToolFailure as failure:
        raise _invalid(
            message=f"locator.where is not a condition query_records accepts: {failure.error_object.message}", locator_field="where"
        ) from failure
    if single_row:
        inexact = [column for column, ops in _where_operators(where).items() if ops not in ({"eq"}, {"is_null"})]
        if inexact:
            raise _invalid(
                message=f"locator.where of one row takes only eq or is_null conditions, so a reopen finds what the ref named; not exact: {inexact}",
                locator_field="where",
            )
    if single_row:
        key = key_columns(capability)
        operators = _where_operators(where)
        loose = [column for column in identifying_columns(capability) if operators.get(column) not in ({"eq"}, {"is_null"})]
        if loose:
            required = identifying_columns(capability)
            raise _invalid(
                message=f"locator.where must give the columns that identify the row, {required}, with eq (or is_null for a null); "
                f"missing or not exact: {loose}. Every row of query_records has them; of the key {key}, the others may be left out",
                locator_field="where",
                unique_key=key,
            )
    return where


def _declared_source(capability: str, value: Any) -> str:  # noqa: ANN401 -- the caller's JSON
    if not isinstance(value, str) or not value:
        raise _invalid(message="locator.source must be a source declared for the capability", locator_field="source")
    full = _CLASS_NAMES.get((capability, value), value)
    if (capability, full) not in SOURCE_COVERAGE:
        declared = sorted(source for name, source in SOURCE_COVERAGE if name == capability)
        raise _invalid(
            message=f"locator.source {value!r} is not a source of {capability}; declared: {declared}",
            locator_field="source",
            declared_sources=declared,
        )
    return full


def _capability(locator: dict[str, Any]) -> tuple[str, CapabilityQueryProfile]:
    capability = _text(locator, "capability", limit=128)
    try:
        return capability, query_profile(capability)
    except (KeyError, ToolFailure) as exc:
        raise _invalid(message=f"locator.capability {capability!r} is not a capability", locator_field="capability") from exc


def _field_and_pointer(locator: dict[str, Any], columns: tuple[str, ...] | None) -> None:
    if "field" in locator:
        field = _text(locator, "field", limit=128)
        if columns is not None and field not in columns:
            raise _invalid(message=f"locator.field {field!r} is not a column of the capability", locator_field="field", valid_fields=list(columns))
    if "pointer" in locator:
        pointer = _text(locator, "pointer", limit=512)
        if "field" not in locator or not pointer.startswith("/"):
            raise _invalid(message="locator.pointer is a JSON pointer (starting with /) into locator.field's value", locator_field="pointer")


def row_target(ref_text: str, where: Any) -> RowRef:  # noqa: ANN401 -- the caller's JSON
    """The row a report names (ADR-0318): a ``_ref``, and the condition of a ``row`` locator that says which row was meant."""
    ref = decode_row_ref(ref_text)
    try:
        profile = query_profile(ref.capability)
    except (KeyError, ToolFailure) as exc:
        raise _invalid(message=f"the ref names an unknown capability {ref.capability!r}", locator_field="ref") from exc
    _store_where(profile, ref.capability, where, single_row=True)
    return ref


def _validate_row(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- the tool says only which kinds are allowed
    capability, profile = _capability(locator)
    source = _declared_source(capability, locator["source"])
    _store_where(profile, capability, locator["where"], single_row=True)
    _field_and_pointer(locator, profile.fields)
    try:
        ref = decode_row_ref(_text(locator, "ref", limit=2048))
    except ToolFailure as failure:
        raise _invalid(message=f"locator.ref is not a _ref this server returns: {failure.error_object.message}", locator_field="ref") from failure
    if (ref.capability, ref.host_id, ref.artifact_id, ref.source) != (capability, host_id, artifact_id, source):
        raise _invalid(
            message="locator.ref names another capability, source, host or artifact than the locator and the observation", locator_field="ref"
        )
    return {**locator, "source": source}


def _validate_group(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- see _validate_row
    """The identity of one group in the result of the stored call: one value (null allowed) for each column it was keyed by."""
    group = locator["group"]
    if not isinstance(group, dict) or not group or not all(value is None or isinstance(value, (str, int, float, bool)) for value in group.values()):
        raise _invalid(message="locator.group is an object with one scalar (or null) value for each group_by column", locator_field="group")
    return dict(locator)


def _validate_adhoc_row(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- see _validate_row
    _integer(locator, "row", minimum=0)
    _field_and_pointer(locator, None)
    return dict(locator)


def _validate_hit(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- see _validate_row
    """The identity of one hit of the stored search, copied from the item: the artifact and path it names, and its place in the item's own terms."""
    if "artifact_id" in locator and _text(locator, "artifact_id", limit=128) != artifact_id:
        raise _invalid(message="locator.artifact_id is the artifact of the hit, the observation's artifact_id", locator_field="artifact_id")
    _relative_path(locator, "path")
    _integer(locator, "offset", minimum=0)
    if "line" in locator:
        _integer(locator, "line", minimum=1)
    if "encoding" in locator:
        _text(locator, "encoding", limit=128)
    space, store = locator.get("offset_space"), locator.get("store_id")
    if "offset_space" in locator and space not in {"physical", "compressed_store"}:
        raise _invalid(message="locator.offset_space is 'physical' or 'compressed_store', as the item gives it", locator_field="offset_space")
    if (space == "compressed_store") != ("store_id" in locator) or ("store_id" in locator and (not isinstance(store, str) or not store)):
        raise _invalid(message="a compressed_store position goes with its store_id, and no other position has one", locator_field="store_id")
    return {**locator, "artifact_id": artifact_id}


def _validate_call(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- see _validate_row
    return dict(locator)


def _validate_memory_region(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- see _validate_row
    match = _REGION_ID.match(_text(locator, "region_id", limit=512))
    if match is None or match["artifact"] != artifact_id:
        raise _invalid(
            message="locator.region_id is '<artifact_id>:<pid>:<region start>' of the observation's memory artifact, as list_memory_region_coverage returns it",
            locator_field="region_id",
        )
    return dict(locator)


def _validate_evidence_entry(locator: dict[str, Any], tool: str, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ARG001 -- see _validate_row
    _relative_path(locator, "path", empty=True)
    return dict(locator)


_VALIDATORS = {
    "row": _validate_row,
    "group": _validate_group,
    "adhoc_row": _validate_adhoc_row,
    "hit": _validate_hit,
    "call": _validate_call,
    "memory_region": _validate_memory_region,
    "evidence_entry": _validate_evidence_entry,
}


def validate_locator(tool: str, locator: Any, *, host_id: str, artifact_id: str) -> dict[str, Any]:  # noqa: ANN401 -- the caller's JSON
    """The locator in its stored form, or ``E_RECORD_INVALID`` naming the shape ``tool`` takes."""
    if tool not in TOOL_KINDS:
        raise _invalid(
            message=f"tool {tool!r} is not one whose results an observation can cite; valid tools: {list(TOOL_KINDS)}",
            locator_field="tool",
            valid_tools=list(TOOL_KINDS),
        )
    kinds = TOOL_KINDS[tool]
    if not isinstance(locator, dict) or locator.get("kind") not in kinds:
        raise _invalid(
            message=f"the locator of a {tool} observation is an object of kind {list(kinds)}", locator_field="kind", valid_kinds=list(kinds)
        )
    required, optional = KIND_FIELDS[locator["kind"]]
    missing = [name for name in required if name not in locator]
    unknown = sorted(set(locator) - {*required, *optional})
    if missing or unknown:
        raise _invalid(
            message=f"the {locator['kind']} locator takes {list(required)} and optionally {list(optional)}"
            + (f"; missing {missing}" if missing else "")
            + (f"; not accepted {unknown}" if unknown else ""),
            locator_field=(missing or unknown)[0],
            required_fields=list(required),
            optional_fields=list(optional),
        )
    return _VALIDATORS[locator["kind"]](locator, tool, host_id, artifact_id)


#: Each citable tool's own checks of a call, made before it reads anything (``check_arguments`` of its module).
_TOOL_CHECKS: dict[str, Callable[[McpContext, dict[str, Any]], None]] = {
    "summarize_records": summarize_check,
    "search_strings": search_check,
    "get_adhoc_result": adhoc_result_check,
    "read_evidence_file": read_file_check,
    "query_registry_adhoc": registry_check,
    "list_memory_region_coverage": memory_check,
    "list_evidence_files": list_files_check,
}


def check_arguments(context: McpContext, tool: str, locator: dict[str, Any], arguments: dict[str, Any], *, case_id: str) -> None:
    """The stored call must be one the tool accepts, and the locator must name an item of its result (nothing is run).

    A row is checked by its ``ref`` instead (see :meth:`_Writer._check_row_citation`). The tool's own refusal is raised as it is,
    so a call the tool would not take is refused with the code and the message the tool gives.
    """
    if locator["kind"] == "row":
        return
    from atoami.mcp.server import TOOLS  # noqa: PLC0415 -- the server imports this module through the tool registry

    spec = next(spec for spec in TOOLS if spec.name == tool)
    try:
        check_input_schema(spec, arguments)
    except MCPError as failure:
        raise _invalid(message=f"arguments are not a call {tool} accepts: {failure.error.message}", locator_field="arguments") from failure
    check_known_parameters(spec, arguments)
    if arguments.get("case_id") != case_id:
        raise _invalid(message=f"arguments.case_id must be {case_id!r}, the case of this record", locator_field="arguments")
    check_where_size(context, arguments)
    _TOOL_CHECKS[tool](context, arguments)
    if tool == "summarize_records" and set(locator["group"]) != set(arguments["group_by"]):
        raise _invalid(message="locator.group names the group_by columns of the stored call, each once", locator_field="group")


def reopen_call(locator: dict[str, Any], *, tool: str, case_id: str, host_id: str, artifact_id: str, arguments: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0913 -- the call is fully described by these
    """The call that reads the cited place again: ``{"tool": ..., "arguments": ...}`` and, for an item in a result, ``select``. Nothing is run.

    A row is read again by its key. Every other citation reruns the stored call exactly, and the item is picked from its result.
    """
    kind = locator["kind"]
    if kind == "row":
        row_arguments = {
            "case_id": case_id,
            "host_id": host_id,
            "artifact_id": artifact_id,
            "capability": locator["capability"],
            "source": locator["source"],
            "where": locator["where"],
        }
        if "field" in locator:
            row_arguments["fields"] = [locator["field"]]
        return {"tool": "query_records", "arguments": row_arguments}
    call: dict[str, Any] = {"tool": tool, "arguments": arguments}
    if kind == "group":
        call["select"] = {"group": locator["group"]}
    elif kind == "adhoc_row":
        call["select"] = {"_row": locator["row"], **{name: locator[name] for name in ("field", "pointer") if name in locator}}
    elif kind == "hit":
        call["select"] = {name: value for name, value in locator.items() if name != "kind"}
    elif kind == "memory_region":
        call["select"] = {"region_id": locator["region_id"]}
    elif kind == "evidence_entry":
        call["select"] = {"path": locator["path"]}
    return call
