# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the parameter texts are the catalog's own Japanese strings
"""The shape of a tool definition, and the checks every call passes through before its handler.

docs/mcp/07-tool-catalog.md is the contract for names, input tables, descriptions and
annotations; this module is only the container they are written into.

Argument checking is split exactly where docs/mcp/03-error-model.md puts the boundary:
what the input schema can express (type, enum, ``required``) is checked against that
schema and fails as a protocol error; what it cannot (an unknown parameter name, a value
outside a configured range) is checked by the server and fails as a tool error that names
the valid parameters. The schemas deliberately never declare ``additionalProperties:
false`` -- that would turn the second kind into the first and leave the model with
"the call did not go through" instead of the key it misspelled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, ToolAnnotations

from atoami.mcp.errors import ToolFailure
from atoami.mcp.paging import canonical_json

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from pydantic import BaseModel

    from atoami.mcp.access_log import AccessEntry
    from atoami.mcp.context import McpContext

#: The order ``tools/list`` returns, which is the order of the table in docs/mcp/07-tool-catalog.md
#: 「ツール一覧」. Tools not implemented yet are absent from the list but keep their place here.
TOOL_ORDER: tuple[str, ...] = (
    "get_investigation_guide",
    "list_cases",
    "list_hosts",
    "list_artifacts",
    "list_capabilities",
    "list_intents",
    "query_records",
    "query_by_intent",
    "summarize_records",
    "list_evidence_files",
    "read_evidence_file",
    "read_rdp_cache_sheet",
    "search_strings",
    "list_compressed_store_owners",
    "list_memory_region_coverage",
    "query_registry_adhoc",
    "start_adhoc_analysis",
    "get_adhoc_result",
    "start_indicator_search",
    "list_adhoc_jobs",
    "list_adhoc_tools",
    "get_case_status",
    "get_operation_status",
    "record_investigation",
    "get_investigation_record",
    "start_analysis",
    "start_extraction",
    "start_verification",
    "start_adhoc_derivation",
    "cancel_analysis",
)

#: 「アノテーション方針」: discovery and status tools read and never write, whatever the config.
READ_ONLY_ANNOTATIONS = ToolAnnotations(read_only_hint=True, idempotent_hint=True, destructive_hint=False, open_world_hint=False)

#: A tool that reads but may append to ``access_log.sqlite`` (level ``all``), so it is neither read-only
#: nor idempotent; the annotation is static, so it must hold under every configuration
#: (docs/mcp/07-tool-catalog.md「アノテーション方針」).
AUDITED_READ_ANNOTATIONS = ToolAnnotations(read_only_hint=False, idempotent_hint=False, destructive_hint=False, open_world_hint=False)

#: Shared input properties (docs/mcp/07-tool-catalog.md「共通入力パラメータ」). The default and the
#: upper bound of ``limit`` come from ``mcp.query`` and are checked by the server, so the schema
#: only states the type.
CASE_ID_PROPERTY: dict[str, Any] = {"type": "string"}
LIMIT_PROPERTY: dict[str, Any] = {"type": "integer", "description": "既定20、上限100"}
MAX_VALUE_CHARS_PROPERTY: dict[str, Any] = {"type": "integer", "description": "各文字列を返す文字数。既定1024、上限65536"}
VALUE_OFFSET_PROPERTY: dict[str, Any] = {"type": "integer", "description": "各文字列を何文字目から返すか。既定0"}
MAX_ARRAY_ITEMS_PROPERTY: dict[str, Any] = {
    "type": "integer",
    "description": "各配列（配列の中の配列を除く）を返す要素の数。0以上（0は中身を返さず、元の要素の数を`_truncated`に返す）。既定100、上限10000",
}
ARRAY_OFFSET_PROPERTY: dict[str, Any] = {"type": "integer", "description": "各配列（配列の中の配列を除く）を何番目の要素から返すか。既定0"}
CURSOR_PROPERTY: dict[str, Any] = {
    "type": "string",
    "description": "続き取得用カーソル。発行した呼び出しと同じ条件の引数で渡す（違えば`E_QUERY_CURSOR_INVALID`が違う引数の名前を返す）",
}


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One tool: its contract strings, its result model and the function that serves it."""

    name: str
    description: str
    #: Input properties in the order of the input table. ``required`` names the mandatory ones.
    properties: dict[str, dict[str, Any]]
    result_model: type[BaseModel]
    #: A plain function runs in a worker thread; a coroutine function is awaited on the server's loop, so a tool that waits
    #: (``get_operation_status``) can do so without holding a thread.
    handler: Callable[[McpContext, dict[str, Any]], BaseModel] | Callable[[McpContext, dict[str, Any]], Awaitable[BaseModel]]
    annotations: ToolAnnotations
    required: tuple[str, ...] = field(default=())
    #: Parameters the tool does not offer on purpose, as opposed to ones it has never heard of: naming one is
    #: ``E_TOOL_PARAM_UNSUPPORTED`` (docs/mcp/07-tool-catalog.md「公開する書き込み操作の境界」), not an unknown name.
    unsupported: tuple[str, ...] = field(default=())
    #: Builds the access-log entry for one call (successful or not); ``None`` for tools that are never logged.
    audit: Callable[[McpContext, dict[str, Any], BaseModel | ToolFailure], AccessEntry] | None = None

    @property
    def input_schema(self) -> dict[str, Any]:
        schema: dict[str, Any] = {"type": "object", "properties": self.properties}
        if self.required:
            schema["required"] = list(self.required)
        return schema


def in_catalog_order(specs: Iterable[ToolSpec]) -> tuple[ToolSpec, ...]:
    """Return ``specs`` in the catalog's order; a name the catalog does not list is a programming error."""
    return tuple(sorted(specs, key=lambda spec: TOOL_ORDER.index(spec.name)))


def check_input_schema(spec: ToolSpec, arguments: dict[str, Any]) -> None:
    """Fail as a protocol error when ``arguments`` violate what the input schema declares."""
    error = best_match(Draft202012Validator(spec.input_schema).iter_errors(arguments))
    if error is not None:
        location = ".".join(str(part) for part in error.absolute_path)
        raise MCPError(code=INVALID_PARAMS, message=f"invalid arguments for {spec.name}: {location + ': ' if location else ''}{error.message}")


def check_known_parameters(spec: ToolSpec, arguments: dict[str, Any]) -> None:
    """Reject a parameter the tool does not declare, naming the ones it does (``E_QUERY_INVALID_PARAM``).

    A parameter the tool withholds on purpose is refused first, under its own code.
    """
    withheld = sorted(set(arguments) & set(spec.unsupported))
    if withheld:
        raise ToolFailure(
            error_code="E_TOOL_PARAM_UNSUPPORTED",
            message=f"{spec.name} does not offer {withheld}; ask the investigator if that operation is needed",
            details={"field": withheld[0], "unsupported_parameters": withheld},
        )
    unknown = sorted(set(arguments) - set(spec.properties))
    if unknown:
        valid = list(spec.properties)
        raise ToolFailure(
            error_code="E_QUERY_INVALID_PARAM",
            message=f"{spec.name} does not accept {unknown}; valid parameters: {valid}",
            details={"field": unknown[0], "unknown_parameters": unknown, "valid_parameters": valid},
        )


def check_where_size(context: McpContext, arguments: dict[str, Any]) -> None:
    """Refuse a ``where`` over ``mcp.query.max_where_bytes``, measured on the value as received (ADR-0223)."""
    if "where" not in arguments:
        return
    ceiling = context.mcp_config.mcp.query.max_where_bytes
    size = len(canonical_json(arguments["where"]))
    if size > ceiling:
        raise ToolFailure(
            error_code="E_QUERY_INVALID_PARAM",
            message=(
                f"where is {size} bytes as JSON, over the limit of {ceiling}; split the values of an in over several calls "
                "and combine the results, or select with fewer values (prefix, contains or a range)"
            ),
            details={"field": "where", "max_where_bytes": ceiling, "where_bytes": size},
        )


def resolve_limit(context: McpContext, arguments: dict[str, Any]) -> int:
    """Return the page size: ``mcp.query.default_limit`` when omitted, else the request within ``1..max_limit``."""
    query = context.mcp_config.mcp.query
    # JSON Schema's ``integer`` accepts ``1.0``; a float would reach slicing as a TypeError.
    limit = int(arguments.get("limit", query.default_limit))
    if not 1 <= limit <= query.max_limit:
        raise ToolFailure(
            error_code="E_QUERY_INVALID_PARAM",
            message=f"limit must be between 1 and {query.max_limit}",
            details={"field": "limit", "max_limit": query.max_limit},
        )
    return limit
