# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool description is the catalog's own Japanese string
"""``get_investigation_guide``: the guide text bundled with the server (docs/mcp/07-tool-catalog.md「支援ツール」, ADR-0174).

The text is the package data ``atoami/mcp/guide/<topic>.md``, returned as it is, so the guide always matches
the version of the server that serves it.
"""

from __future__ import annotations

from importlib import resources
from typing import TYPE_CHECKING, Any, Literal, get_args

from atoami.mcp.envelopes import ObjectEnvelope
from atoami.mcp.tools import READ_ONLY_ANNOTATIONS, ToolSpec

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

Topic = Literal["overview", "memory", "memory_code", "windows_artifacts", "event_logs", "disk_image", "memory_and_disk", "adhoc", "evidence_access"]
TOPICS: tuple[str, ...] = get_args(Topic)


class InvestigationGuideResult(ObjectEnvelope):
    """The requested ``topic`` and the text of its guide file."""

    topic: Topic
    content: str


def _get_investigation_guide(_context: McpContext, arguments: dict[str, Any]) -> InvestigationGuideResult:
    topic = arguments["topic"]
    content = resources.files("atoami.mcp.guide").joinpath(f"{topic}.md").read_text(encoding="utf-8")
    return InvestigationGuideResult(topic=topic, content=content, warnings=[])


GET_INVESTIGATION_GUIDE_TOOL = ToolSpec(
    name="get_investigation_guide",
    description=(
        'フォレンジック調査の進め方の手引きを返す。調査を始めるときに `topic="overview"` を読み、そこで示される topic を必要に応じて読む。\n'
        "手引きはこのサーバのツールでの調べ方の出発点であり、全手順ではない。手引きに無い観点でも、証拠が示す方向を優先すること。\n"
        "`topic` は `overview`（全体の進め方と、登録された証拠の種類ごとの入口）、`memory`（メモリイメージの調べ方）、`memory_code`（メモリイメージの注入されたコードの調べ方）、"
        "`windows_artifacts`（ディスク由来のアーティファクトの調べ方）、`event_logs`（イベントログに記録が無い期間の確かめ方）、`disk_image`（ディスクイメージに固有のこと）、`memory_and_disk`（メモリとディスクの突き合わせ）、`adhoc`（アドホックジョブの使い方）、`evidence_access`（証拠のファイルを直接読む・探す）。"
    ),
    properties={"topic": {"type": "string", "enum": list(TOPICS), "description": "手引きの観点（列挙）"}},
    required=("topic",),
    result_model=InvestigationGuideResult,
    handler=_get_investigation_guide,
    annotations=READ_ONLY_ANNOTATIONS,
)
