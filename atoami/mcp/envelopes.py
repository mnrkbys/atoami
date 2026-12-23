# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The result envelope components, as a packaged runtime declaration.

docs/mcp/07-tool-catalog.md「結果エンベロープ」defines four reusable components and the
per-tool contract matrix says which one each tool returns. Every tool's success result
is a Pydantic model whose JSON Schema becomes the tool's ``outputSchema``; those models
extend the components below, so the required keys of every result -- ``items[]``,
``warnings[]``, ``page`` -- are declared once, here, and not restated per tool.

The same reasoning as :mod:`atoami.mcp.query_profile` applies: no wheel
ships ``docs/``, so a component that existed only as a chapter table would not exist
for an installed server. The chapter explains why the components are split the way
they are; this module is what the server and the contract tests load.

``extra`` is allowed on every component because a tool may add its own top-level keys
(``count``, ``applied_fields``, ``truncated``, ...) on top of the component's required
ones; the per-tool models are where the complete key set is closed.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_serializer


class Page(BaseModel):
    """The ``page`` object every ``PagedEnvelope`` carries; a tool may add keys of its own (``get_adhoc_result``'s ``first_row``)."""

    model_config = ConfigDict(extra="allow")

    limit: int
    #: ``None`` says "this result is complete". A ``count_only`` result never carries
    #: ``None``: it is either refused while a write intersects the stores it reads or it
    #: carries a start cursor (docs/mcp/02-query-contract.md「件数のみの取得」).
    next_cursor: str | None


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="allow")

    #: ``W_*`` codes (docs/mcp/03-error-model.md). Empty when there is nothing to warn about,
    #: never absent.
    warnings: list[str]


class ObjectEnvelope(_Envelope):
    """A tool-specific object plus ``warnings[]``."""


class ListEnvelope(_Envelope):
    """``items[]`` plus ``warnings[]``: fixed, repository-sized vocabularies."""

    items: list[Any]


class PagedEnvelope(ListEnvelope):
    """``ListEnvelope`` plus ``page``: every tool that accepts ``limit`` / ``cursor``."""

    page: Page


class IncompleteSource(BaseModel):
    """A source a query reads whose last run did not complete (docs/mcp/02-query-contract.md「最後の実行が完了していないソース」)."""

    model_config = ConfigDict(extra="forbid")

    host_id: str
    artifact_id: str
    capability: str
    source: str
    status: Literal["canceled", "failed", "running", "skipped"]


class QueryEnvelope(PagedEnvelope):
    """``PagedEnvelope`` for the tools that read normalized stores: ``incomplete_sources[]`` beside ``warnings[]``.

    Present only when ``W_QUERY_SOURCE_NOT_COMPLETED`` is returned, absent otherwise.
    """

    incomplete_sources: list[IncompleteSource] | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_incomplete_sources(self, handler: Any) -> dict[str, Any]:  # noqa: ANN401 -- pydantic's serializer-function protocol
        data = handler(self)
        if data.get("incomplete_sources") is None:
            data.pop("incomplete_sources", None)
        return data


class NullExcluded(BaseModel):
    """How many rows a ``where`` column's condition dropped for having no value (docs/mcp/02-query-contract.md「nullの行が外れた0件」)."""

    model_config = ConfigDict(extra="forbid")

    field: str
    rows: int


class FilteredQueryEnvelope(QueryEnvelope):
    """``QueryEnvelope`` for the tools that take ``where``: ``null_excluded[]`` beside ``warnings[]``, only with its warning."""

    null_excluded: list[NullExcluded] | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_incomplete_sources(self, handler: Any) -> dict[str, Any]:  # noqa: ANN401 -- pydantic's serializer-function protocol
        data = handler(self)
        for key in ("incomplete_sources", "null_excluded"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class AdhocTool(BaseModel):
    """The external tool an ad-hoc query ran."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str


class AdhocEnvelope(ListEnvelope):
    """``ListEnvelope`` plus the provenance an un-persisted external-tool result must carry."""

    provenance: Literal["adhoc"]
    tool: AdhocTool
    input: dict[str, Any]


#: The component each name in the contract matrix's「結果エンベロープ」column resolves to.
ENVELOPES: dict[str, type[_Envelope]] = {
    "ListEnvelope": ListEnvelope,
    "PagedEnvelope": PagedEnvelope,
    "ObjectEnvelope": ObjectEnvelope,
    "AdhocEnvelope": AdhocEnvelope,
}
