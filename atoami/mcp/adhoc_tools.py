# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool description and parameter texts are the catalog's own Japanese strings
"""``list_adhoc_tools``: the tools of the ad-hoc catalog this server can run, and the choices they offer (docs/mcp/07-tool-catalog.md, ADR-0171).

Every value comes from the catalog's declarations and the server's configuration (``config/mcp.yaml``, ``tools.yaml``) and
from whether the rule files exist. Whether a tool is available is decided by the same function acceptance uses, so a tool
this reports available is not refused with ``E_ADHOC_TOOL_UNAVAILABLE`` for its configuration. Nothing is started, so no
tool's version is returned, and no path of the server is.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, model_serializer

from atoami.mcp import adhoc_cyberchef, adhoc_memprocfs
from atoami.mcp.adhoc_catalog import ANALYSIS, CATALOG, DERIVATION, AdhocTool, InputUnit, all_tool_names
from atoami.mcp.adhoc_derivation import CARVE_JOB, DUMP_JOB, OUTLOOK_ATTACHMENT_JOB, SEVENZIP_EXTRACT_JOB
from atoami.mcp.adhoc_memory import FILE_JOB, PLUGIN_JOB, JobKind, available_rule_sets, tool_unavailable_reason
from atoami.mcp.envelopes import ListEnvelope
from atoami.mcp.tools import READ_ONLY_ANNOTATIONS, ToolSpec
from atoami.runners.files import cyberchef, outlook_attachment, sevenzip, yara_rule_sets, yara_x
from atoami.runners.memory import memprocfs_owner, memprocfs_regions, memprocfs_yara
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

#: The ``kind`` of the input, and the job kind each value of it names.
_KINDS: dict[str, str] = {"analysis": ANALYSIS, "derivation": DERIVATION}
_STRICT = ConfigDict(extra="forbid")


class RuleSetItem(BaseModel):
    """A name ``yara_x.scan``'s ``rule_set`` accepts, and whether its rule files are there."""

    model_config = _STRICT

    name: str
    source: Literal["yara_forge", "operator"]
    #: The YARA Forge release; ``None`` for the operator's rule sets.
    version: str | None
    available: bool


UnavailableReason = Literal["disabled", "tool_not_configured", "tool_not_found"]


class AdhocToolItem(BaseModel):
    """One declaration of the catalog: a job kind and a tool name."""

    model_config = _STRICT

    tool: str
    kind: Literal["analysis", "derivation"]
    input: Literal["artifact", "file", "file_or_directory"]
    #: ``None`` for a tool that takes every type ``read_evidence_file`` reads.
    artifact_types: list[str] | None
    requires_analysis: bool
    available: bool
    unavailable_reason: UnavailableReason | None
    #: Only ``yara_x.scan`` has one.
    rule_sets: list[RuleSetItem] | None = None
    #: Only when the call names a ``tool``: all the tools' texts together are too long for one response.
    usage: str | None = None
    result_notes: str | None = None

    @model_serializer(mode="wrap")
    def _omit_what_the_tool_lacks(self, handler: Any) -> dict[str, Any]:  # noqa: ANN401 -- pydantic's own serializer handler
        data = handler(self)
        for name in ("rule_sets", "usage", "result_notes"):
            if data[name] is None:
                data.pop(name)
        return data


class ListAdhocToolsResult(ListEnvelope):
    model_config = _STRICT

    items: list[AdhocToolItem]


#: The tools MemProcFS runs, by name, and the acceptance each has.
_MEMPROCFS_JOBS: dict[str, JobKind] = {
    memprocfs_yara.TOOL: adhoc_memprocfs.JOB,
    memprocfs_owner.TOOL: adhoc_memprocfs.OWNER_JOB,
    memprocfs_regions.PE_HEADERS_TOOL: adhoc_memprocfs.PE_HEADERS_JOB,
    memprocfs_regions.VAD_DUMP_TOOL: adhoc_memprocfs.VAD_DUMP_JOB,
}


def _job_kind(tool: AdhocTool) -> JobKind:
    """The acceptance of this declaration: the same ``JobKind`` ``start_adhoc_analysis`` / ``start_adhoc_derivation`` runs it under."""
    if tool.name == cyberchef.TOOL:
        return adhoc_cyberchef.ANALYSIS_JOB if tool.kind == ANALYSIS else adhoc_cyberchef.DERIVATION_JOB
    if tool.name == sevenzip.EXTRACT_TOOL:
        return SEVENZIP_EXTRACT_JOB
    if tool.name == outlook_attachment.TOOL:
        return OUTLOOK_ATTACHMENT_JOB
    if tool.name in _MEMPROCFS_JOBS:
        return _MEMPROCFS_JOBS[tool.name]
    if tool.kind == ANALYSIS:
        return FILE_JOB if tool.input_unit is InputUnit.FILE else PLUGIN_JOB
    return CARVE_JOB if tool.input_unit is InputUnit.FILE else DUMP_JOB


def _input_of(tool: AdhocTool) -> Literal["artifact", "file", "file_or_directory"]:
    if tool.input_unit is InputUnit.ARTIFACT:
        return "artifact"
    return "file_or_directory" if tool.reads_directories else "file"


def _artifact_types(tool: AdhocTool) -> list[str] | None:
    if tool.accepted_artifact_types is not None:
        return list(tool.accepted_artifact_types)
    return None if tool.artifact_type is None else [tool.artifact_type.value]


def _item(context: McpContext, tool: AdhocTool, *, described: bool) -> AdhocToolItem:
    available = _job_kind(tool).available(context, {"tool": tool.name})
    reason: UnavailableReason | None = None
    if not available:
        enabled = getattr(context.mcp_config.mcp.adhoc, str(tool.config_section)).enabled
        # In the order 06章 gives: switched off, then no path set, then a path that names no file. A tool that runs no external
        # program (``carve.range``, ``prefetch.*``) is unavailable only when switched off, so it never reaches the second step. ``cyberchef.bake``
        # needs two paths (Node.js and the CyberChef directory) and says which of the three it is for the pair.
        if tool.name == cyberchef.TOOL:
            reason = adhoc_cyberchef.unavailable_reason(context)
        else:
            reason = tool_unavailable_reason(context, tool.external_tool) if enabled and tool.runs_program else "disabled"
            # ``memprocfs.yara`` also needs the YARA library in the package: the path is set and names a file, yet what it needs is not found (ADR-0209).
            if reason is None and tool.name == memprocfs_yara.TOOL:
                reason = "tool_not_found"
    return AdhocToolItem(
        tool=tool.name,
        kind="analysis" if tool.kind == ANALYSIS else "derivation",
        input=_input_of(tool),
        artifact_types=_artifact_types(tool),
        requires_analysis=tool.artifact_type is ArtifactType.MEMORY_DIR and tool.requires_warmup,
        available=available,
        unavailable_reason=reason,
        rule_sets=_rule_sets(context) if tool.name == yara_x.SCAN_TOOL else None,
        usage=tool.usage if described else None,
        result_notes=tool.result_notes if described else None,
    )


def _rule_sets(context: McpContext) -> list[RuleSetItem]:
    """The names ``rule_set`` accepts and whether each one's rule files are there (the check acceptance makes), without their paths."""
    return [
        RuleSetItem(
            name=source.name,
            source="yara_forge" if source.name.startswith(yara_rule_sets.FORGE_PREFIX) else "operator",
            version=source.version,
            available=bool(yara_rule_sets.rule_files(source.path)),
        )
        for source in available_rule_sets(context).values()
    ]


def _list_adhoc_tools(context: McpContext, arguments: dict[str, Any]) -> ListAdhocToolsResult:
    kind, name = arguments.get("kind"), arguments.get("tool")
    wanted = [tool for tool in CATALOG if (kind is None or tool.kind == _KINDS[kind]) and (name is None or tool.name == name)]
    return ListAdhocToolsResult(items=[_item(context, tool, described=name is not None) for tool in wanted], warnings=[])


LIST_ADHOC_TOOLS_TOOL = ToolSpec(
    name="list_adhoc_tools",
    description=(
        "アドホックジョブで実行できるツール（`start_adhoc_analysis` / `start_adhoc_derivation` の `tool`）を列挙し、\n"
        "それぞれがこのサーバで使えるか、何を入力に取るか、ツール固有の選択肢（`yara_x.scan` の `rule_set` に使える名前等）を返す。\n"
        "ジョブを投入する前に、使うツールが使えるか、どの名前を渡せるかを確かめるときに使う。\n"
        "`tool` を指定すると、そのツールの `args` の形（`usage`）と結果を読むときの注意（`result_notes`）も返す。ジョブを投入する前に読む。"
    ),
    properties={
        "kind": {"type": "string", "enum": list(_KINDS), "description": "`analysis` / `derivation`（列挙）。省略時は両方"},
        "tool": {"type": "string", "enum": all_tool_names(), "description": "カタログのツール名（列挙）で絞る"},
    },
    result_model=ListAdhocToolsResult,
    handler=_list_adhoc_tools,
    annotations=READ_ONLY_ANNOTATIONS,
)
