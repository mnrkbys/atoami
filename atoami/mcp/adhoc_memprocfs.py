# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The acceptance of ``memprocfs.yara`` and ``memprocfs.string_owner`` (docs/mcp/06-evidence-access.md「MemProcFSのYARA走査」「MemProcFSの文字列の持ち主」, ADR-0208, ADR-0213).

It is accepted as the ad-hoc Volatility jobs are -- a ``memory_dir`` of the case, the ``mcp.adhoc.memory`` switch, concurrency, time and
rows -- with three differences: the arguments are its own, the rules come from ``rules`` or a ``rule_set`` of the server, and the image
needs no Volatility warm-up, because MemProcFS reads it itself. The worker body is in :mod:`atoami.runners.memory.adhoc_worker`.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from atoami.mcp.adhoc_derivation import DUMP_JOB
from atoami.mcp.adhoc_memory import PLUGIN_JOB, _configured_tool_path, _resolved_rule_set, _tool_path_resolves, _validated_strings_files
from atoami.mcp.errors import ToolFailure
from atoami.runners.memory import memprocfs_owner, memprocfs_regions, memprocfs_yara
from atoami.runners.memory.adhoc import AdhocParamError

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext
    from atoami.mcp.evidence_target import EvidenceTarget


def _validate(arguments: dict[str, Any], context: McpContext) -> None:
    """The argument table and the rule set the request names (a name the server has, whose files are there)."""
    try:
        memprocfs_yara.validate_args(arguments.get("tool"), arguments.get("args"))
    except AdhocParamError as exc:
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=exc.reason, details={"field": exc.field}) from exc
    _resolved_rule_set(context, arguments)


def _stored_fields(arguments: dict[str, Any], context: McpContext) -> dict[str, Any]:
    """The rule set as the server resolved it, which ``job.json`` keeps beside the request (its ``sha256`` is added when the job finishes)."""
    source = _resolved_rule_set(context, arguments)
    return {} if source is None else {"rule_set": {"name": source.name, "path": str(source.path), "version": source.version}}


def _available(context: McpContext, _arguments: dict[str, Any]) -> bool:
    """Whether the ad-hoc memory jobs are switched on, ``tools.memprocfs`` names a file and its venv is not seen to lack the YARA library.

    Without the library MemProcFS ends a search at once with nothing read, which cannot be told from rules that did not load (ADR-0209). The
    files are read, not the driver asked: listing the tools starts no program. A venv that cannot be looked into is not taken as missing it.
    """
    if not (context.mcp_config.mcp.adhoc.memory.enabled and _tool_path_resolves(context, memprocfs_yara.TOOLS_KEY)):
        return False
    tool_path = _configured_tool_path(context, memprocfs_yara.TOOLS_KEY)
    assert tool_path is not None  # noqa: S101 -- _tool_path_resolves found it
    return memprocfs_yara.yara_library_in_venv(tool_path) is not False


def _unavailable_message(_arguments: dict[str, Any]) -> str:
    return f"{memprocfs_yara.TOOL} is not available on this server (mcp.adhoc.memory.enabled, the tools.yaml path of {memprocfs_yara.TOOLS_KEY}, or the YARA library of its package)"


def _prepare(_context: McpContext, _target: EvidenceTarget, _arguments: dict[str, Any]) -> None:
    """Nothing to check beforehand: MemProcFS reads the image itself, so no analysis of it need exist."""


JOB = replace(
    PLUGIN_JOB,
    validate=_validate,
    validate_files=None,
    # The rules travel in a file of the job directory and the image and page files are named as the worker resolves them: no command line to measure.
    require_launchable=lambda _context, _arguments, _prepared, _job: None,
    stored_fields=_stored_fields,
    available=_available,
    unavailable_message=_unavailable_message,
    prepare=_prepare,
)


def _validate_owner(arguments: dict[str, Any], _context: McpContext) -> None:
    """The argument table of ``memprocfs.string_owner``: the positions, under the Volatility plugin's bounds."""
    try:
        memprocfs_owner.validate_args(arguments.get("tool"), arguments.get("args"))
    except AdhocParamError as exc:
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=exc.reason, details={"field": exc.field}) from exc


def _available_owner(context: McpContext, _arguments: dict[str, Any]) -> bool:
    """Whether the ad-hoc memory jobs are switched on and ``tools.memprocfs`` names a file; the YARA library is not needed (ADR-0213)."""
    return bool(context.mcp_config.mcp.adhoc.memory.enabled and _tool_path_resolves(context, memprocfs_owner.TOOLS_KEY))


def _owner_unavailable_message(_arguments: dict[str, Any]) -> str:
    return f"{memprocfs_owner.TOOL} is not available on this server (mcp.adhoc.memory.enabled, or the tools.yaml path of {memprocfs_owner.TOOLS_KEY})"


OWNER_JOB = replace(
    JOB,
    validate=_validate_owner,
    # The positions name files of the memory_dir, checked as the Volatility plugin's are (the main image or a page file the extraction scanned).
    validate_files=_validated_strings_files,
    stored_fields=lambda _arguments, _context: {},
    available=_available_owner,
    unavailable_message=_owner_unavailable_message,
)


# --- memprocfs.pe_headers and memprocfs.vad_dump (06章「MemProcFSによる領域のダンプとPEヘッダー」, ADR-0218) -----------------------------------


def _available_regions(context: McpContext, _arguments: dict[str, Any]) -> bool:
    """Whether the ad-hoc memory jobs are switched on and ``tools.memprocfs`` names a file; neither tool needs the YARA library or forensic mode."""
    return bool(context.mcp_config.mcp.adhoc.memory.enabled and _tool_path_resolves(context, memprocfs_regions.TOOLS_KEY))


def _regions_unavailable_message(arguments: dict[str, Any]) -> str:
    return (
        f"{arguments.get('tool')} is not available on this server (mcp.adhoc.memory.enabled, or the tools.yaml path of {memprocfs_regions.TOOLS_KEY})"
    )


def _validate_pe_headers(arguments: dict[str, Any], _context: McpContext) -> None:
    """The argument table of ``memprocfs.pe_headers``: ``pid``, 1 to 16 values, as for the Volatility tool."""
    try:
        memprocfs_regions.validate_pe_headers_args(arguments.get("tool"), arguments.get("args"))
    except AdhocParamError as exc:
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=exc.reason, details={"field": exc.field}) from exc


def _validate_vad_dump(arguments: dict[str, Any], context: McpContext) -> None:
    """The argument table of ``memprocfs.vad_dump`` (``pid`` and ``address``, both required) and the cap, as for ``windows.vadinfo.VadInfo``."""
    try:
        memprocfs_regions.validate_vad_dump_args(
            arguments.get("tool"),
            arguments.get("args"),
            max_bytes=arguments.get("max_bytes"),
            limit=context.mcp_config.mcp.adhoc.memory.dump_max_bytes,
        )
    except AdhocParamError as exc:
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=exc.reason, details={"field": exc.field}) from exc


PE_HEADERS_JOB = replace(
    OWNER_JOB,
    validate=_validate_pe_headers,
    validate_files=None,
    available=_available_regions,
    unavailable_message=_regions_unavailable_message,
)

#: A dump job is accepted as a ``windows.vadinfo.VadInfo`` dump is (the byte cap kept in ``job.json``), without the Volatility warm-up and without a command line to measure.
VAD_DUMP_JOB = replace(
    DUMP_JOB,
    validate=_validate_vad_dump,
    require_launchable=lambda _context, _arguments, _prepared, _job: None,
    available=_available_regions,
    unavailable_message=_regions_unavailable_message,
    prepare=_prepare,
)
