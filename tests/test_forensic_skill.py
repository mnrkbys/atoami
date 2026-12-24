# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Check the committed forensic skill against its maintained sources."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from atoami.mcp.investigation_locator import KIND_FIELDS, TOOL_KINDS
from atoami.mcp.investigation_ops import VIEWPOINTS
from scripts.forensic_triage import generate
from tests.test_mcp_investigation_record import Investigation, finding, make_case


def test_generated_forensic_skill_is_current() -> None:
    generator = Path(__file__).resolve().parents[1] / "scripts" / "forensic_triage" / "generate.py"
    subprocess.run([sys.executable, str(generator), "--check"], check=True)  # noqa: S603 -- repository-owned generator


def test_portable_outputs_keep_labels_and_internal_links(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sources = tmp_path / "forensic-triage"
    sources.mkdir()
    flow = sources / "investigation-flow.md"
    citations = '[資料A](https://example.org/a_(b))・[資料B](http://example.org/b "文献名")'
    flow.write_text(f"[Windows](windows-identity.md)\n## Linux のホストに置き換える問い\n{citations}\n", encoding="utf-8")
    (sources / "windows-identity.md").write_text("[共通](investigation-flow.md)", encoding="utf-8")
    (sources / "report.md").write_text(citations, encoding="utf-8")
    monkeypatch.setattr(generate, "DOCS", tmp_path)

    outputs = generate.build()
    for path in ("SKILL.md", "references/linux.md"):
        text = outputs[generate.SKILL / path]
        assert "資料A・資料B" in text
        assert "example.org" not in text
    skill = outputs[generate.SKILL / "SKILL.md"]
    for anchor in ("forensic-investigation-flow", "forensic-windows-identity"):
        assert f"](#{anchor})" in skill
        assert f'<a id="{anchor}"></a>' in skill
    assert "[linux.md](references/linux.md)" in skill
    assert "references/report.md" not in skill
    assert citations in flow.read_text(encoding="utf-8")


@pytest.mark.parametrize("source", ["<https://example.org/source>", "https://example.org/raw"])
def test_external_urls_without_descriptive_labels_are_rejected(source: str) -> None:
    with pytest.raises(ValueError, match="descriptive Markdown label"):
        generate.without_external_links(source)


def test_guide_and_record_viewpoints_match_the_skill() -> None:
    skill = (generate.SKILL / "SKILL.md").read_text(encoding="utf-8")
    guide = (generate.ROOT / "atoami/mcp/guide/overview.md").read_text(encoding="utf-8")

    rows = skill.split("\n報告の8つの観点", 1)[1].split("\n\n")[1].splitlines()
    assert len(rows) == 8
    labels, questions = zip(*(row.rsplit(" ", 1) for row in rows), strict=True)
    report = guide.split("\n## 報告\n", 1)[1].split("\n## ", 1)[0]
    guide_rows = report.split("\n\n")[-1].splitlines()
    assert list(labels) == [f"{number}. {row.removeprefix('- ')}" for number, row in enumerate(guide_rows, 1)]
    assert questions == tuple(f"`{viewpoint}`" for viewpoint in VIEWPOINTS)


def test_skill_lists_each_locator_with_its_required_fields() -> None:
    skill = (generate.SKILL / "SKILL.md").read_text(encoding="utf-8")
    table = skill.split("| 観測を得たツール |", 1)[1].split("\n\n", 1)[0]
    rows = table.splitlines()[2:]
    for tool, kinds in TOOL_KINDS.items():
        for kind in kinds:
            (row,) = [line for line in rows if f"`{tool}`" in line and f"| `{kind}` |" in line]
            required, _ = KIND_FIELDS[kind]
            for field in required:
                if field != "kind":
                    assert f"`{field}`" in row


def test_report_sections_and_followup_columns() -> None:
    skill = (generate.SKILL / "SKILL.md").read_text(encoding="utf-8")
    report = skill.split("\n# 調査報告の書式\n", 1)[1]
    headings = [line for line in report.splitlines() if line.startswith("## ")]
    assert headings == [
        "## 1. 影響と確度 `impact`",
        "## 2. UTC 時系列と横展開 `timeline`",
        "## 3. 対象と振る舞い `behavior`",
        "## 4. 反証と未解決点 `limitations`",
        "## 5. 調査範囲と完全性 `coverage`",
    ]
    assert "問い｜現時点の判断｜確度｜根拠の原位置と値｜実際の照会範囲" in report  # noqa: RUF001 -- literal Japanese column separators


def test_report_only_example_and_detailed_preflight(tmp_path: Path) -> None:
    skill = (generate.SKILL / "SKILL.md").read_text(encoding="utf-8")
    common, detailed = skill.split("### 詳しい記録だけの手順", 1)
    ops = json.loads(common.split("```json\n", 1)[1].split("```", 1)[0])
    report = Investigation(make_case(tmp_path))
    saved = report.write("draft", ops)
    assert (saved["investigation_id"], saved["report_no"]) == (report.id, 1)
    sections = ops[-1]["sections"]
    assert report.read("report")["items"][0]["text"] == sections[0]["text"]

    # The same sections would silently omit a registered finding without the detailed check.
    report.write("checkpoint", [finding("F1")])
    (view,) = [json.loads(part) for part in detailed.split("`")[1::2] if part.startswith('{"view"')]
    result = report.read(**view, as_of=report.base, sections=sections)
    assert result["items"][0]["diagnostics"]["missing"]["examples"][0]["id"] == "F1"
