# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The MCP server: tool listing, call dispatch and the shape of every result.

The server is transport-independent. :func:`build_server` returns a low-level SDK
``Server``; the transport (stdio or Streamable HTTP) is chosen by whoever runs it, and the
in-process test client connects to the same object (docs/design/14-quality-and-ops.md 14.8節).
The low-level server is used rather than the decorator API because the contract fixes things
that API decides for itself: the tool list is static and ordered, argument problems split
into protocol errors and ``E_QUERY_INVALID_PARAM`` by where the constraint is written
(docs/mcp/03-error-model.md), and a success carries one object twice -- as
``structuredContent`` and as the same JSON in a TextContent.

Protocol negotiation, the version headers and the server identity on the wire belong to the
SDK. ``name`` and ``version`` are the only things this module hands it
(docs/mcp/01-api-overview.md「互換性ターゲット」).
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

import anyio
from mcp import types
from mcp.server import Server
from mcp.shared.exceptions import MCPError

from atoami.core.failure import is_disk_full
from atoami.mcp.access_log import W_ACCESS_LOG_WRITE_FAILED, AccessEventType, AccessLogWriteError, append_access_entry
from atoami.mcp.adhoc_derivation import START_ADHOC_DERIVATION_TOOL
from atoami.mcp.adhoc_memory import START_MEMORY_PLUGIN_TOOL
from atoami.mcp.adhoc_registry import QUERY_REGISTRY_ADHOC_TOOL
from atoami.mcp.adhoc_result import GET_MEMORY_PLUGIN_RESULT_TOOL, LIST_ADHOC_JOBS_TOOL
from atoami.mcp.adhoc_tools import LIST_ADHOC_TOOLS_TOOL
from atoami.mcp.case_status import GET_CASE_STATUS_TOOL
from atoami.mcp.catalog import existing_case_dir
from atoami.mcp.discovery import DISCOVERY_TOOLS
from atoami.mcp.errors import ToolFailure, unattributed_disk_full_failure
from atoami.mcp.evidence_files import LIST_EVIDENCE_FILES_TOOL
from atoami.mcp.evidence_read import READ_EVIDENCE_FILE_TOOL
from atoami.mcp.guide_tool import GET_INVESTIGATION_GUIDE_TOOL
from atoami.mcp.indicator_search import START_INDICATOR_SEARCH_TOOL
from atoami.mcp.investigation_record import INVESTIGATION_RECORD_TOOLS
from atoami.mcp.memory_region_coverage import LIST_MEMORY_REGION_COVERAGE_TOOL
from atoami.mcp.operation_status import GET_OPERATION_STATUS_TOOL
from atoami.mcp.operations import OPERATION_TOOLS
from atoami.mcp.query_by_intent import QUERY_BY_INTENT_TOOL
from atoami.mcp.query_records import QUERY_RECORDS_TOOL
from atoami.mcp.rdp_sheet import READ_RDP_CACHE_SHEET_TOOL, RdpCacheSheetResult
from atoami.mcp.response_size import text_of
from atoami.mcp.search_strings import SEARCH_STRINGS_TOOL
from atoami.mcp.store_owners import LIST_COMPRESSED_STORE_OWNERS_TOOL
from atoami.mcp.summarize_records import SUMMARIZE_RECORDS_TOOL
from atoami.mcp.tools import ToolSpec, check_input_schema, check_known_parameters, check_where_size, in_catalog_order
from atoami.version import get_version

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from mcp.server import ServerRequestContext
    from pydantic import BaseModel

    from atoami.mcp.context import McpContext

logger = logging.getLogger(__name__)

#: Identity every protocol revision reports. The ``mcp_`` prefix is left off tool names because
#: the server name already supplies the context (docs/mcp/07-tool-catalog.md「命名規約」).
SERVER_NAME = "atoami"

#: Every tool this build serves, in the catalog's order. Later slices add their tools here.
TOOLS: tuple[ToolSpec, ...] = in_catalog_order(
    (
        GET_INVESTIGATION_GUIDE_TOOL,
        *DISCOVERY_TOOLS,
        QUERY_RECORDS_TOOL,
        QUERY_BY_INTENT_TOOL,
        SUMMARIZE_RECORDS_TOOL,
        SEARCH_STRINGS_TOOL,
        LIST_COMPRESSED_STORE_OWNERS_TOOL,
        LIST_MEMORY_REGION_COVERAGE_TOOL,
        GET_CASE_STATUS_TOOL,
        GET_OPERATION_STATUS_TOOL,
        *INVESTIGATION_RECORD_TOOLS,
        *OPERATION_TOOLS,
        LIST_EVIDENCE_FILES_TOOL,
        READ_EVIDENCE_FILE_TOOL,
        READ_RDP_CACHE_SHEET_TOOL,
        QUERY_REGISTRY_ADHOC_TOOL,
        START_MEMORY_PLUGIN_TOOL,
        LIST_ADHOC_JOBS_TOOL,
        LIST_ADHOC_TOOLS_TOOL,
        START_ADHOC_DERIVATION_TOOL,
        GET_MEMORY_PLUGIN_RESULT_TOOL,
        START_INDICATOR_SEARCH_TOOL,
    )
)


def _definition(spec: ToolSpec) -> types.Tool:
    return types.Tool(
        name=spec.name,
        description=spec.description,
        input_schema=spec.input_schema,
        output_schema=spec.result_model.model_json_schema(),
        annotations=spec.annotations,
    )


def _result(body: BaseModel) -> types.CallToolResult:
    """Carry a success result as ``structuredContent`` and as the same JSON in a TextContent.

    The text is a compatibility projection for clients that do not read ``structuredContent``;
    both come from one dump so that neither can gain a key the other lacks
    (docs/mcp/07-tool-catalog.md「結果の表現」).
    """
    structured = body.model_dump(mode="json")
    content: list[types.ContentBlock] = [types.TextContent(type="text", text=text_of(structured))]
    if isinstance(body, RdpCacheSheetResult):
        data, mime_type = body.image()
        content.append(types.ImageContent(type="image", data=data, mime_type=mime_type))
    return types.CallToolResult(
        content=content,
        structured_content=structured,
        is_error=False,
    )


def _failure(error: ToolFailure) -> types.CallToolResult:
    """Carry a tool error as one TextContent holding the error object, without ``structuredContent``.

    ``structuredContent`` must conform to the tool's ``outputSchema``, which describes only the success
    result, and clients validate it even when ``isError`` is true (docs/adr/0206).
    """
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text_of(error.error_object.model_dump(mode="json")))],
        is_error=True,
    )


def _client_name(ctx: ServerRequestContext[Any]) -> str | None:
    """The caller's self-declared client name, if the connection carries one. It identifies nobody (docs/design/03 3.6節)."""
    params = getattr(ctx.session, "client_params", None)
    info = getattr(params, "client_info", None)
    name = getattr(info, "name", None)
    return name if isinstance(name, str) and name else None


async def _execute(spec: ToolSpec, context: McpContext, arguments: dict[str, Any]) -> BaseModel | ToolFailure:
    """Run the handler; a failure is a value here, because the access log records failed calls too."""
    try:
        check_known_parameters(spec, arguments)
        check_where_size(context, arguments)
        if inspect.iscoroutinefunction(spec.handler):
            return await cast("Callable[[McpContext, dict[str, Any]], Awaitable[BaseModel]]", spec.handler)(context, arguments)
        return await anyio.to_thread.run_sync(cast("Callable[[McpContext, dict[str, Any]], BaseModel]", spec.handler), context, arguments)
    except ToolFailure as failure:
        return failure
    except Exception as exc:
        if is_disk_full(exc):
            # A store read answers a full disk at the store itself, where its coordinates are known
            # (read_scope, record_sql, search_strings); what escapes to here is a space exhaustion the
            # handler tied to no store, and the case root is the only location it can name.
            logger.exception("tool %s stopped on a full disk", spec.name)
            full_disk = unattributed_disk_full_failure(exc, context.cases_dir)
            assert full_disk is not None  # noqa: S101 -- is_disk_full(exc) holds, and this answers it with a failure
            return full_disk
        # The cause stays in the server log; the model gets a failure it can report, not a traceback.
        logger.exception("tool %s failed unexpectedly", spec.name)
        return ToolFailure(error_code="E_INTERNAL", message=f"{spec.name} failed unexpectedly; the server log has the cause")


def _recorded(level: str, event_type: AccessEventType) -> bool:
    """Whether ``mcp.access_log.level`` asks for this event: ``off`` none, ``evidence`` all but queries, ``all`` everything."""
    return level == "all" or (level == "evidence" and event_type is not AccessEventType.QUERY)


def _append_access_entry(spec: ToolSpec, context: McpContext, arguments: dict[str, Any], outcome: BaseModel | ToolFailure) -> bool:
    """Append the call's access-log entry if the level and the case call for one. ``False`` means the write failed."""
    if spec.audit is None:
        return True
    entry = spec.audit(context, arguments, outcome)
    case_dir = existing_case_dir(context.cases_dir, entry.case_id)
    if case_dir is None or not _recorded(context.mcp_config.mcp.access_log.level, entry.event_type):
        return True
    try:
        append_access_entry(case_dir, entry)
    except AccessLogWriteError:
        logger.warning("access log of case %r could not be written", entry.case_id, exc_info=True)
        return False
    return True


async def _record(spec: ToolSpec, context: McpContext, arguments: dict[str, Any], outcome: BaseModel | ToolFailure) -> None:
    """Record the call, and say so in the result if the record could not be kept (the read itself succeeded)."""
    if spec.audit is None:
        return  # a tool that is never logged takes no worker slot for it
    written = await anyio.to_thread.run_sync(_append_access_entry, spec, context, arguments, outcome)
    warnings = getattr(outcome, "warnings", None)
    if not written and isinstance(warnings, list):
        warnings.append(W_ACCESS_LOG_WRITE_FAILED)


def build_server(context: McpContext, *, version: str | None = None) -> Server[Any]:
    """Build the server for ``context``; ``version`` defaults to the ``VERSION`` file's value."""
    specs = {spec.name: spec for spec in TOOLS}
    definitions = [_definition(spec) for spec in TOOLS]

    async def on_list_tools(_ctx: ServerRequestContext[Any], _params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
        return types.ListToolsResult(tools=definitions)

    async def on_call_tool(ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
        spec = specs.get(params.name)
        if spec is None:
            raise MCPError(code=types.INVALID_PARAMS, message=f"unknown tool {params.name!r}")
        arguments = params.arguments or {}
        # The input schema is checked first: whatever it can express is the SDK-visible protocol
        # error. Only then does the server judge what the schema cannot (docs/mcp/03-error-model.md).
        check_input_schema(spec, arguments)
        call_context = replace(context, actor_client=_client_name(ctx))
        outcome = await _execute(spec, call_context, arguments)
        await _record(spec, call_context, arguments, outcome)
        return _failure(outcome) if isinstance(outcome, ToolFailure) else _result(outcome)

    # No ``listChanged``: the tool set is static (docs/mcp/07-tool-catalog.md「`tools/list`の安定性」).
    return Server(SERVER_NAME, version=version or get_version(), on_list_tools=on_list_tools, on_call_tool=on_call_tool)
