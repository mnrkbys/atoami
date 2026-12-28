# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool descriptions are the catalog's own Japanese strings
"""The five discovery tools: ``list_cases``, ``list_hosts``, ``list_artifacts``, ``list_capabilities``, ``list_intents``.

Names, input tables and descriptions are docs/mcp/07-tool-catalog.md「発見系ツール」; what they
mean is docs/mcp/02-query-contract.md. Discovery is where an investigation starts, so a
silent omission here narrows everything after it: every paged result is bound to the
generation it was read from and refuses to continue across a change (「ケース発見のページング」,
「ケース目録のページング」).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict

from atoami.core.meta import completed_runner_entries, load_meta_json
from atoami.mcp.adhoc_registry import registry_adhoc_available
from atoami.mcp.catalog import (
    case_set_generation,
    load_catalog,
    sample_visible_cases,
)
from atoami.mcp.envelopes import ListEnvelope, Page, PagedEnvelope
from atoami.mcp.errors import ToolFailure
from atoami.mcp.paging import decode_cursor, encode_cursor, page_after
from atoami.mcp.query_profile import (
    NORMALIZED_SCHEMA_VERSION,
    SOURCE_COVERAGE,
    query_profile,
    source_coverage,
)
from atoami.mcp.tools import (
    CASE_ID_PROPERTY,
    CURSOR_PROPERTY,
    LIMIT_PROPERTY,
    READ_ONLY_ANNOTATIONS,
    ToolSpec,
    resolve_limit,
)
from atoami.runners.time_kind_meanings import time_kinds
from atoami.vocabulary import ArtifactType, Capability, HostOS

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

_STRICT = ConfigDict(extra="forbid")


# --- result models ----------------------------------------------------------------------


class CaseItem(BaseModel):
    model_config = _STRICT

    case_id: str
    name: str


class ListCasesResult(PagedEnvelope):
    model_config = _STRICT

    items: list[CaseItem]


class HostItem(BaseModel):
    model_config = _STRICT

    host_id: str
    hostname: str | None
    os: HostOS


class ListHostsResult(PagedEnvelope):
    model_config = _STRICT

    items: list[HostItem]


class ArtifactItem(BaseModel):
    model_config = _STRICT

    artifact_id: str
    type: ArtifactType
    #: The origin of a derived artifact (07章「list_artifacts」); ``None`` for one that is not derived. Identifiers only, no arguments.
    derived_from: dict[str, str] | None


class ListArtifactsResult(PagedEnvelope):
    model_config = _STRICT

    items: list[ArtifactItem]


Coverage = Literal["full", "detection_filtered", "config_scoped", "class_scoped"]


class CapabilitySource(BaseModel):
    model_config = _STRICT

    source: str
    coverage: Coverage
    primary: bool
    summarizable_fields: list[str]


class AdhocInfo(BaseModel):
    model_config = _STRICT

    tool: str
    #: Whether this server can run it now: the same conditions as an analysis run's RECmd, and the switch is on.
    available: bool


class CapabilityGroup(BaseModel):
    """The names of the Capabilities that share a prefix: what a call without ``capability`` returns (ADR-0235)."""

    model_config = _STRICT

    prefix: str
    capabilities: list[str]


class TimeKindItem(BaseModel):
    """One ``time_kind`` a pattern-B Capability can write, and what that time is (docs/mcp/08, ADR-0251)."""

    model_config = _STRICT

    time_kind: str
    #: One line saying what the time is; ``None`` where the Capability has not declared it yet (then ``note`` says so).
    meaning: str | None
    #: ``registry_entries`` only: the RECmd plugin that writes this kind (the key's own time has none).
    scope: str | None
    note: str | None


class CapabilityItem(BaseModel):
    """What querying one Capability needs, returned when ``capability`` names it."""

    model_config = _STRICT

    capability: str
    schema_version: str
    time_field: str | None
    evidence_derived: bool
    sources: list[CapabilitySource]
    fields: list[str]
    default_fields: list[str]
    filterable: dict[str, list[str]]
    #: The ``time_kind`` values of a pattern-B Capability with what each one is; empty for one that has no ``time_kind``.
    time_kinds: list[TimeKindItem]
    #: The ad-hoc query tool that reaches past this Capability's coverage, or ``None`` when there is none.
    adhoc: AdhocInfo | None


class ListCapabilitiesResult(ListEnvelope):
    model_config = _STRICT

    items: list[CapabilityItem] | list[CapabilityGroup]


class IntentItem(BaseModel):
    model_config = _STRICT

    intent: str
    description: str
    required_tags: list[str]


class ListIntentsResult(ListEnvelope):
    model_config = _STRICT

    items: list[IntentItem]


# --- handlers ---------------------------------------------------------------------------


def _changed_manifest(case_id: str) -> ToolFailure:
    return ToolFailure(
        error_code="E_QUERY_CASE_MANIFEST_CHANGED",
        message=f"case {case_id!r} was changed while its catalog was being paged; restart from the first page",
        details={"case_id": case_id, "restart_from_first_page": True},
    )


def _list_cases(context: McpContext, arguments: dict[str, Any]) -> ListCasesResult:
    """Page the visible cases ascending by ``case_id``, never across a change of the case set (「変化の検出」)."""
    limit = resolve_limit(context, arguments)
    cursor = decode_cursor(arguments["cursor"], tool="list_cases", query={}) if "cursor" in arguments else None

    before = sample_visible_cases(context.cases_dir)
    generation = case_set_generation(before)
    if cursor is not None and cursor.generation != generation:
        raise _case_set_changed()
    page, more = page_after(before, key=lambda sample: sample.case_id, after=cursor.after if cursor else None, limit=limit)
    # A case created or deleted while the page was being built makes it a page of a set that never existed.
    if case_set_generation(sample_visible_cases(context.cases_dir)) != generation:
        raise _case_set_changed()

    next_cursor = encode_cursor(tool="list_cases", query={}, generation=generation, after=page[-1].case_id) if more else None
    return ListCasesResult(
        items=[CaseItem(case_id=sample.case_id, name=sample.name) for sample in page],
        page=Page(limit=limit, next_cursor=next_cursor),
        warnings=[],
    )


def _case_set_changed() -> ToolFailure:
    return ToolFailure(
        error_code="E_QUERY_CASE_SET_CHANGED",
        message="the set of cases changed while it was being listed; restart from the first page",
        details={"restart_from_first_page": True},
    )


def _list_hosts(context: McpContext, arguments: dict[str, Any]) -> ListHostsResult:
    case_id = arguments["case_id"]
    limit = resolve_limit(context, arguments)
    catalog = load_catalog(context.cases_dir, case_id)
    query = {"case_id": case_id}
    cursor = decode_cursor(arguments["cursor"], tool="list_hosts", query=query) if "cursor" in arguments else None
    if cursor is not None and cursor.generation != catalog.updated_at:
        raise _changed_manifest(case_id)

    page, more = page_after(catalog.hosts, key=lambda host: host.host_id, after=cursor.after if cursor else None, limit=limit)
    next_cursor = encode_cursor(tool="list_hosts", query=query, generation=catalog.updated_at, after=page[-1].host_id) if more else None
    return ListHostsResult(
        items=[HostItem(host_id=host.host_id, hostname=host.hostname, os=host.os) for host in page],
        page=Page(limit=limit, next_cursor=next_cursor),
        warnings=[],
    )


def _list_artifacts(context: McpContext, arguments: dict[str, Any]) -> ListArtifactsResult:
    case_id = arguments["case_id"]
    host_id = arguments["host_id"]
    limit = resolve_limit(context, arguments)
    catalog = load_catalog(context.cases_dir, case_id)
    # The type filter is part of the query: carrying a cursor over to another filter would read another result set.
    query = {"case_id": case_id, "host_id": host_id, "type": arguments.get("type")}
    cursor = decode_cursor(arguments["cursor"], tool="list_artifacts", query=query) if "cursor" in arguments else None
    # Before the host lookup: a host deleted between pages is a change of the catalog, not an unknown host.
    if cursor is not None and cursor.generation != catalog.updated_at:
        raise _changed_manifest(case_id)
    host = next((candidate for candidate in catalog.hosts if candidate.host_id == host_id), None)
    if host is None:
        raise ToolFailure(
            error_code="E_INPUT_NOT_FOUND",
            message=f"host {host_id!r} is not registered in case {case_id!r}; call list_hosts for the registered hosts",
            details={"case_id": case_id, "host_id": host_id},
        )

    artifacts = [artifact for artifact in host.artifacts if "type" not in arguments or artifact.type.value == arguments["type"]]
    page, more = page_after(artifacts, key=lambda artifact: artifact.artifact_id, after=cursor.after if cursor else None, limit=limit)
    next_cursor = encode_cursor(tool="list_artifacts", query=query, generation=catalog.updated_at, after=page[-1].artifact_id) if more else None
    return ListArtifactsResult(
        items=[ArtifactItem(artifact_id=artifact.artifact_id, type=artifact.type, derived_from=artifact.derived_from) for artifact in page],
        page=Page(limit=limit, next_cursor=next_cursor),
        warnings=[],
    )


def _case_sources(context: McpContext, case_id: str) -> set[tuple[str, str]]:
    """The ``(capability, runner)`` pairs this case holds a completed result for.

    Read from each ``<host>/<artifact>/<capability>/_meta.json`` (docs/design/09-result-store.md)
    through the scheduler's own reader of it, so "completed" means what the scheduler means.
    The stores themselves are not opened.
    """
    catalog = load_catalog(context.cases_dir, case_id)
    found: set[tuple[str, str]] = set()
    for host in catalog.hosts:
        for artifact in host.artifacts:
            # Every Capability, not the ones the current config maps to this artifact type: what a case
            # holds is what its results say, and the config may have changed since they were produced.
            for capability in Capability:
                meta_path = context.cases_dir / case_id / host.host_id / artifact.artifact_id / capability.value / "_meta.json"
                try:
                    meta = load_meta_json(meta_path)
                except (OSError, ValueError) as exc:
                    msg = f"_meta.json of {host.host_id}/{artifact.artifact_id}/{capability.value} in case {case_id!r} cannot be read"
                    raise ToolFailure(error_code="E_INTERNAL", message=msg, details={"case_id": case_id}) from exc
                found.update((capability.value, str(entry["runner"])) for entry in completed_runner_entries(meta) if "runner" in entry)
    return found


def _adhoc(context: McpContext, capability: str) -> AdhocInfo | None:
    """Only ``registry_entries`` has a way past its coverage (RECmd's map decides what was normalized)."""
    return (
        AdhocInfo(tool="query_registry_adhoc", available=registry_adhoc_available(context)) if capability == Capability("registry_entries") else None
    )


#: What a ``time_kind`` without a declared meaning says: the reader must not take the kind's name for the kind of event.
_UNDECLARED_MEANING = "意味は未宣言。名前から時刻の種類（イベントの時刻か、記録・ファイルの時刻か）を推測しない"


def _capability_item(context: McpContext, capability: str, runners: list[str]) -> CapabilityItem:
    profile = query_profile(capability)
    configured_primary = context.mcp_config.mcp.primary_source.get(Capability(capability))
    return CapabilityItem(
        capability=capability,
        schema_version=NORMALIZED_SCHEMA_VERSION,
        time_field=profile.time_field[0] if profile.time_field else None,
        evidence_derived=profile.evidence_derived,
        sources=[
            CapabilitySource(
                source=runner,
                coverage=cast("Coverage", source_coverage(capability, runner)),  # SOURCE_COVERAGE holds only these values
                # With no default source configured every source is returned when ``source`` is
                # omitted (docs/mcp/02-query-contract.md「既定ソース規約」), so each one is the default.
                primary=configured_primary is None or runner == configured_primary,
                summarizable_fields=list(profile.summarizable_fields),
            )
            for runner in runners
        ],
        fields=list(profile.fields),
        default_fields=list(profile.default_fields),
        filterable={name: list(operators) for name, operators in profile.filterable.items()},
        time_kinds=[
            TimeKindItem(time_kind=entry.time_kind, meaning=entry.meaning, scope=entry.scope, note=None if entry.meaning else _UNDECLARED_MEANING)
            for entry in time_kinds(capability)
        ],
        adhoc=_adhoc(context, capability),
    )


def _list_capabilities(context: McpContext, arguments: dict[str, Any]) -> ListCapabilitiesResult:
    requested = arguments.get("capability")
    available = [capability.value for capability in Capability]
    if requested is not None and requested not in available:
        raise ToolFailure(
            error_code="E_QUERY_CAPABILITY_NOT_FOUND",
            message=f"capability {requested!r} does not exist",
            details={"capability": requested, "available_capabilities": available},
        )
    case_sources = _case_sources(context, arguments["case_id"]) if "case_id" in arguments else None

    listed: list[tuple[str, list[str]]] = []  # the same Capabilities qualify with or without ``capability`` (ADR-0235)
    for capability in Capability:
        if requested not in (None, capability.value):
            continue
        mapping = context.runtime_config.capabilities.get(capability)
        configured = [runner.class_name for runner in mapping.runners] if mapping else []
        if case_sources is None:
            # ``enabled`` says what the next run will execute, which is what is retrievable only in general.
            runners = [runner.class_name for runner in mapping.runners if runner.enabled] if mapping else []
        else:
            # A case lists what it holds completed results for, whatever the config says now: a runner may
            # have been disabled or removed since, and its retained results are still evidence.
            # A pair with no coverage declaration (08章) cannot be described honestly, so it is left out; only a
            # runner that no longer exists in the code can be in that state.
            held = {
                runner
                for held_capability, runner in case_sources
                if held_capability == capability.value and (held_capability, runner) in SOURCE_COVERAGE
            }
            runners = [runner for runner in configured if runner in held] + sorted(held - set(configured))
        # A Capability with no source cannot be queried, so it is not offered as retrievable.
        if runners:
            listed.append((capability.value, runners))
    if requested is not None:
        return ListCapabilitiesResult(items=[_capability_item(context, name, runners) for name, runners in listed], warnings=[])
    return ListCapabilitiesResult(items=_by_prefix([name for name, _ in listed]), warnings=[])


def _by_prefix(names: list[str]) -> list[CapabilityGroup]:
    """The names grouped by their prefix up to the first ``_``, groups in the order their prefix first appears (ADR-0235)."""
    groups: dict[str, list[str]] = {}
    for name in names:
        groups.setdefault(name[: name.index("_") + 1], []).append(name)
    return [CapabilityGroup(prefix=prefix, capabilities=members) for prefix, members in groups.items()]


def _list_intents(context: McpContext, _arguments: dict[str, Any]) -> ListIntentsResult:
    return ListIntentsResult(
        items=[
            IntentItem(intent=name, description=intent.description, required_tags=list(intent.required_tags))
            for name, intent in context.mcp_config.intents.items()
        ],
        warnings=[],
    )


# --- tool definitions --------------------------------------------------------------------

DISCOVERY_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="list_cases",
        description="解析対象として登録されているケースの一覧を返す。調査の起点として最初に呼ぶ。",
        properties={"limit": LIMIT_PROPERTY, "cursor": CURSOR_PROPERTY},
        result_model=ListCasesResult,
        handler=_list_cases,
        annotations=READ_ONLY_ANNOTATIONS,
    ),
    ToolSpec(
        name="list_hosts",
        description="指定ケースに登録されているホストの一覧を返す。ホストごとにOSが異なるため、後続のCapability選択の前提になる。",
        properties={"case_id": CASE_ID_PROPERTY, "limit": LIMIT_PROPERTY, "cursor": CURSOR_PROPERTY},
        required=("case_id",),
        result_model=ListHostsResult,
        handler=_list_hosts,
        annotations=READ_ONLY_ANNOTATIONS,
    ),
    ToolSpec(
        name="list_artifacts",
        description=(
            "指定ホストに登録されているアーティファクトの一覧を返す。実ファイルシステム上のパスは返さない。\n"
            "派生アーティファクトは出所（`derived_from`）を返す。`derived_files` は、どのアーティファクトから、どのツールで書き出したかが分かる（引数と入力のファイルは `list_evidence_files` の `dump`）。"
        ),
        properties={
            "case_id": CASE_ID_PROPERTY,
            "host_id": {"type": "string"},
            "type": {"type": "string", "enum": [artifact_type.value for artifact_type in ArtifactType], "description": "ArtifactTypeで絞り込む"},
            "limit": LIMIT_PROPERTY,
            "cursor": CURSOR_PROPERTY,
        },
        required=("case_id", "host_id"),
        result_model=ListArtifactsResult,
        handler=_list_artifacts,
        annotations=READ_ONLY_ANNOTATIONS,
    ),
    ToolSpec(
        name="list_capabilities",
        description=(
            "取得可能なCapabilityと、それぞれの取得元Runner・網羅特性を返す。\n"
            "`query_records` を呼ぶ前に、どのCapabilityとどのソースを見るべきかを判断するために使う。\n"
            "`capability` を指定しなければ、Capabilityの名前だけを名前の接頭辞（最初の `_` まで。`vol_`・`mpfs_`・`chromium_` 等）ごとにまとめて返す。\n"
            "引くと決めたCapabilityを `capability` に指定すると、`sources`（取得元Runner・`coverage`・`primary`）・`time_field`・`evidence_derived`・\n"
            "`fields`（指定できる列）・`default_fields`・`filterable`（`where` が受理する列と演算子）・`summarizable_fields`（`summarize_records` の軸）・`time_kinds`（時刻ごとに行が分かれる場合の `time_kind` の値と、その時刻が何か）を返す。\n"
            '`event_log_coverage`の読み方は`get_investigation_guide`の`topic="event_logs"`にある。'
        ),
        properties={
            "case_id": {"type": "string", "description": "指定時は当該ケースに実在するソースのみ"},
            "capability": {"type": "string", "description": "特定Capabilityに絞り、列と演算子も返す"},
        },
        result_model=ListCapabilitiesResult,
        handler=_list_capabilities,
        annotations=READ_ONLY_ANNOTATIONS,
    ),
    ToolSpec(
        name="list_intents",
        description="複数Capabilityを横断する取得意図（intent）の一覧を返す。`query_by_intent` を呼ぶ前に使う。",
        properties={},
        result_model=ListIntentsResult,
        handler=_list_intents,
        annotations=READ_ONLY_ANNOTATIONS,
    ),
)
