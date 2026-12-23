# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``get_investigation_guide`` (docs/design/14-quality-and-ops.md GUIDE-001 to 005, ADR-0174)."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from mcp import types
from mcp.shared.exceptions import MCPError

from atoami.mcp.guide_tool import GET_INVESTIGATION_GUIDE_TOOL, TOPICS
from atoami.mcp.server import TOOLS
from tests.mcp_harness import error, make_context, ok, with_client

GUIDE_DIR = Path(__file__).resolve().parents[1] / "atoami" / "mcp" / "guide"
REPO_ROOT = GUIDE_DIR.parents[2]


def test_the_topics_and_the_guide_files_correspond_one_to_one() -> None:
    """GUIDE-001: no file without a topic and no topic without a file."""
    enum = GET_INVESTIGATION_GUIDE_TOOL.properties["topic"]["enum"]
    assert enum == list(TOPICS)
    assert {path.stem for path in GUIDE_DIR.glob("*.md")} == set(enum)


@pytest.mark.parametrize("topic", TOPICS)
def test_each_guide_is_at_most_8000_characters(topic: str) -> None:
    """GUIDE-002."""
    assert len((GUIDE_DIR / f"{topic}.md").read_text(encoding="utf-8")) <= 8000


@pytest.mark.parametrize("topic", TOPICS)
def test_a_call_returns_the_file_as_it_is(tmp_path: Path, topic: str) -> None:
    """GUIDE-003: the content is the file, the topic is the one asked for, warnings are empty, and the result fits the outputSchema."""
    context = make_context(tmp_path / "cases")
    body = ok(context, "get_investigation_guide", {"topic": topic})
    assert body == {"topic": topic, "content": (GUIDE_DIR / f"{topic}.md").read_text(encoding="utf-8"), "warnings": []}

    async def scenario(client):
        return (await client.list_tools()).tools

    tool = next(item for item in with_client(context, scenario) if item.name == "get_investigation_guide")
    Draft202012Validator(tool.output_schema).validate(body)


def test_it_is_the_first_tool_and_read_only_without_an_audit_record() -> None:
    assert TOOLS[0] is GET_INVESTIGATION_GUIDE_TOOL
    annotations = GET_INVESTIGATION_GUIDE_TOOL.annotations
    assert (annotations.read_only_hint, annotations.idempotent_hint, annotations.destructive_hint, annotations.open_world_hint) == (
        True,
        True,
        False,
        False,
    )
    assert GET_INVESTIGATION_GUIDE_TOOL.audit is None
    assert "case_id" not in GET_INVESTIGATION_GUIDE_TOOL.properties


@pytest.mark.parametrize("arguments", [{"topic": "registry"}, {}])
def test_an_unknown_or_missing_topic_is_refused_by_the_schema(tmp_path: Path, arguments: dict[str, str]) -> None:
    """GUIDE-004: a protocol error, not a tool error."""

    async def scenario(client):
        with pytest.raises(MCPError) as caught:
            await client.call_tool("get_investigation_guide", arguments)
        return caught.value

    assert with_client(make_context(tmp_path / "cases"), scenario).code == types.INVALID_PARAMS


def test_an_extra_case_id_is_an_unknown_parameter(tmp_path: Path) -> None:
    """GUIDE-004."""
    body = error(make_context(tmp_path / "cases"), "get_investigation_guide", {"topic": "overview", "case_id": "IR-1"})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["unknown_parameters"] == ["case_id"]
    assert body["details"]["valid_parameters"] == ["topic"]


def test_the_wheel_carries_every_guide_file(tmp_path: Path) -> None:
    """GUIDE-005: a built wheel holds guide/*.md, so an installed server can answer every topic."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is needed to build the wheel")
    # Build from a copy so the build directories stay out of the working tree.
    source = tmp_path / "source"
    source.mkdir()
    shutil.copy(REPO_ROOT / "pyproject.toml", source)
    shutil.copy(REPO_ROOT / "LICENSE", source)
    shutil.copytree(REPO_ROOT / "atoami", source / "atoami", ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run([uv, "build", "--wheel", "--out-dir", str(tmp_path / "dist"), str(source)], check=True, capture_output=True)  # noqa: S603 -- fixed arguments
    with zipfile.ZipFile(next((tmp_path / "dist").glob("*.whl"))) as archive:
        names = set(archive.namelist())
    assert {f"atoami/mcp/guide/{topic}.md" for topic in TOPICS} <= names
