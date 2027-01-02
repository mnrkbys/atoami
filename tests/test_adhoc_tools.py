# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``list_adhoc_tools`` (docs/design/14-quality-and-ops.md 14.56 YRS-017, ADR-0171).

The tool reads the catalog's declarations, the server's configuration and the rule files; nothing here starts a job or a
program, so the contexts are the repository's own configuration with ``tools.yaml`` and a few switches changed.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from mcp.shared.exceptions import MCPError

from atoami.mcp.adhoc_catalog import ANALYSIS, CATALOG, DERIVATION
from atoami.mcp.adhoc_derivation import START_ADHOC_DERIVATION_TOOL
from atoami.mcp.adhoc_memory import START_MEMORY_PLUGIN_TOOL
from atoami.mcp.adhoc_tools import LIST_ADHOC_TOOLS_TOOL
from atoami.mcp.errors import ToolFailure
from atoami.mcp.server import TOOLS
from atoami.mcp.tools import check_input_schema, check_known_parameters
from atoami.runners.files import yara_rule_sets
from tests.cyberchef_support import stand_in_install
from tests.mcp_harness import make_context
from tests.test_file_jobs import stub_tool_files

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

#: Every external tool the catalog runs, as ``tools.yaml`` names it. The paths are never run here, only looked for in the file.
ALL_TOOLS = {
    "volatility3": "/tools/vol",
    "yara_x": "/tools/yr",
    "die": "/tools/diec",
    "capa": "/tools/capa",
    "floss": "/tools/floss",
    "evtx_dump": "/tools/evtx_dump",
    "speakeasy": "/tools/speakeasy",
    "sevenzip": "/tools/7zz",
    "juntei": "/tools/juntei",
    "memprocfs": "/tools/memprocfs-python",
}
RULES = "rule hello { condition: true }\n"


def _server(
    tmp_path: Path,
    *,
    tools: dict[str, str] | None = None,
    forge: Path | None = None,
    rule_sets: dict[str, str] | None = None,
    disabled: tuple[str, ...] = (),
) -> McpContext:
    """The repository's configuration with the ``tools.yaml`` given (all the catalog's tools by default), switches turned off, and rule sets set."""
    context = make_context(tmp_path / "cases")
    tools_yaml = tmp_path / "tools.yaml"
    chosen = dict(ALL_TOOLS if tools is None else tools)
    if tools is None:
        chosen |= stand_in_install(tmp_path)
    entries = stub_tool_files(tmp_path, chosen) | ({} if forge is None else {"yara_forge": str(forge)})
    tools_yaml.write_text(yaml.safe_dump({"tools": entries}), encoding="utf-8")
    config = context.mcp_config.model_copy(deep=True)
    for section in disabled:
        getattr(config.mcp.adhoc, section).enabled = False
    config.mcp.adhoc.yara.rule_sets = rule_sets or {}
    return replace(context, mcp_config=config, tools_config_path=tools_yaml)


def _list(context: McpContext, **arguments: object) -> dict[str, Any]:
    check_input_schema(LIST_ADHOC_TOOLS_TOOL, arguments)
    return LIST_ADHOC_TOOLS_TOOL.handler(context, arguments).model_dump()


def _by_tool(result: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(item["tool"], item["kind"]): item for item in result["items"]}


def _forge(tmp_path: Path, release: str = "20261115") -> Path:
    directory = tmp_path / "forge" / release
    directory.mkdir(parents=True)
    for package in yara_rule_sets.FORGE_PACKAGES:
        yara_rule_sets.forge_rule_file(directory, package).write_text(RULES, encoding="utf-8")
    return directory


# --- the items: one per declaration of the catalog ---------------------------------------------------------------------


def test_every_declaration_of_the_catalog_is_one_item_in_the_catalogs_order(tmp_path: Path) -> None:
    """YRS-017: ``windows.memmap.Memmap`` is two items (one per job kind), and the order is the order of the tool enumerations."""
    result = _list(_server(tmp_path))

    expected = [(tool.name, "analysis" if tool.kind == ANALYSIS else "derivation") for tool in CATALOG]
    assert [(item["tool"], item["kind"]) for item in result["items"]] == expected
    assert [kind for name, kind in expected if name == "windows.memmap.Memmap"] == ["analysis", "derivation"]
    assert result["warnings"] == []
    # The two job tools' ``tool`` enumerations are this list's tools, each kind in the same order.
    schema = {spec.name: spec.input_schema for spec in TOOLS}
    for kind, tool in ((ANALYSIS, "start_adhoc_analysis"), (DERIVATION, "start_adhoc_derivation")):
        assert [name for name, item_kind in expected if item_kind == ("analysis" if kind == ANALYSIS else "derivation")] == schema[tool][
            "properties"
        ]["tool"]["enum"]


def test_what_each_tool_takes_is_what_the_catalog_declares(tmp_path: Path) -> None:
    """YRS-017: ``input``, ``artifact_types`` and ``requires_analysis`` of a Volatility tool, the file tools, ``yara_x.scan`` and ``carve.range``."""
    items = _by_tool(_list(_server(tmp_path)))

    memmap = items["windows.memmap.Memmap", "analysis"]
    assert (memmap["input"], memmap["artifact_types"], memmap["requires_analysis"]) == ("artifact", ["memory_dir"], True)
    dump = items["windows.dumpfiles.DumpFiles", "derivation"]
    assert (dump["input"], dump["artifact_types"], dump["requires_analysis"]) == ("artifact", ["memory_dir"], True)
    scan = items["yara_x.scan", "analysis"]
    assert (scan["input"], scan["artifact_types"], scan["requires_analysis"]) == ("file_or_directory", None, False)
    for name in ("yara_x.pe_header", "die.scan", "capa.scan", "floss.strings"):
        item = items[name, "analysis"]
        assert (item["input"], item["artifact_types"], item["requires_analysis"]) == ("file", None, False), name
    carve = items["carve.range", "derivation"]
    assert (carve["input"], carve["requires_analysis"]) == ("file", False)
    # Every type a file is read from, extracted artifacts' (``evtx_dir``) included, but not the two a derivation does not read.
    assert "evtx_dir" in carve["artifact_types"]
    assert {"disk_image", "memory_dir"}.isdisjoint(carve["artifact_types"])
    assert (
        carve["artifact_types"]
        == items["cyberchef.bake", "derivation"]["artifact_types"]
        == items["speakeasy.emulate", "derivation"]["artifact_types"]
    )


def test_only_yara_scan_has_rule_sets_and_no_item_has_a_version_a_path_or_a_trust_mark(tmp_path: Path) -> None:
    """YRS-017: ``rule_sets[]`` is ``yara_x.scan``'s alone, and nothing returned names a server path, a tool version or evidence-derived content."""
    rules = tmp_path / "ops" / "mine.yar"
    rules.parent.mkdir()
    rules.write_text(RULES, encoding="utf-8")
    result = _list(_server(tmp_path, forge=_forge(tmp_path), rule_sets={"mine": str(rules)}))

    for item in result["items"]:
        assert ("rule_sets" in item) == (item["tool"] == "yara_x.scan"), item["tool"]
    text = json.dumps(result)
    assert str(tmp_path) not in text
    assert "version" not in {key for item in result["items"] for key in item}
    assert "content_trust" not in result


# --- available, and why not ---------------------------------------------------------------------------------------------


def test_a_tool_that_is_switched_off_or_has_no_path_is_unavailable_with_its_reason(tmp_path: Path) -> None:
    """YRS-017: ``tools.capa`` unset is ``tool_not_configured``; ``mcp.adhoc.floss.enabled: false`` is ``disabled``; the rest are available."""
    tools = {key: path for key, path in ALL_TOOLS.items() if key != "capa"} | stand_in_install(tmp_path)
    items = _by_tool(_list(_server(tmp_path, tools=tools, disabled=("floss",))))

    capa, floss = items["capa.scan", "analysis"], items["floss.strings", "analysis"]
    assert (capa["available"], capa["unavailable_reason"]) == (False, "tool_not_configured")
    assert (floss["available"], floss["unavailable_reason"]) == (False, "disabled")
    others = [item for key, item in items.items() if key[0] not in {"capa.scan", "floss.strings"}]
    assert all(item["available"] and item["unavailable_reason"] is None for item in others)


def test_cyberchef_needs_node_and_the_installed_directory_and_says_which_is_missing(tmp_path: Path) -> None:
    """CCF-001: switched off is ``disabled``; Node.js or CyberChef not recorded is ``tool_not_configured``; recorded but not there is ``tool_not_found``."""
    installed = stand_in_install(tmp_path)

    def reason(tools: dict[str, str], *, disabled: tuple[str, ...] = ()) -> list[tuple[bool, str | None]]:
        context = _server(tmp_path, disabled=disabled)
        # Written as given: a path that names nothing must stay that (``stub_tool_files`` would give it a file).
        context.tools_config_path.write_text(yaml.safe_dump({"tools": tools}), encoding="utf-8")  # type: ignore[union-attr]
        items = _by_tool(_list(context))
        return [
            (items["cyberchef.bake", kind]["available"], items["cyberchef.bake", kind]["unavailable_reason"]) for kind in ("analysis", "derivation")
        ]

    assert reason(installed) == [(True, None)] * 2
    assert reason(installed, disabled=("cyberchef",)) == [(False, "disabled")] * 2
    assert reason({"node": installed["node"]}) == [(False, "tool_not_configured")] * 2
    assert reason({"cyberchef": installed["cyberchef"]}) == [(False, "tool_not_configured")] * 2
    assert reason({**installed, "node": str(tmp_path / "no-node")}) == [(False, "tool_not_found")] * 2
    assert reason({**installed, "cyberchef": str(tmp_path / "no-dir")}) == [(False, "tool_not_found")] * 2


def test_a_path_that_names_no_file_is_tool_not_found_after_disabled_and_not_configured(tmp_path: Path) -> None:
    """BRF-011: a path set but absent (absolute or relative to the working directory) is ``tool_not_found``; the order is disabled, not configured, not found."""
    context = _server(tmp_path, disabled=("floss",))
    present = stub_tool_files(tmp_path, {"volatility3": "x", "yara_x": "x", "die": "x"})
    # ``floss`` is switched off and its path is missing too; ``capa`` is missing by an absolute path, ``die`` by a relative one.
    absent = {"capa": str(tmp_path / "no-such-capa"), "floss": str(tmp_path / "no-such-floss"), "die": "no-such-dir/diec"}
    context.tools_config_path.write_text(yaml.safe_dump({"tools": {**present, **absent}}), encoding="utf-8")  # type: ignore[union-attr]
    items = _by_tool(_list(context))

    assert (items["capa.scan", "analysis"]["available"], items["capa.scan", "analysis"]["unavailable_reason"]) == (False, "tool_not_found")
    assert (items["floss.strings", "analysis"]["available"], items["floss.strings", "analysis"]["unavailable_reason"]) == (False, "disabled")
    assert (items["die.scan", "analysis"]["available"], items["die.scan", "analysis"]["unavailable_reason"]) == (False, "tool_not_found")
    assert items["yara_x.scan", "analysis"]["available"] is True
    assert items["windows.memmap.Memmap", "analysis"]["available"] is True


def test_switching_a_section_off_takes_all_its_tools_and_the_volatility_tools_follow_memory(tmp_path: Path) -> None:
    """YRS-017: ``mcp.adhoc.yara`` covers ``yara_x.scan`` and the PE tools; ``mcp.adhoc.memory`` covers both Volatility kinds; ``carve`` needs no tool."""
    items = _by_tool(_list(_server(tmp_path, tools={}, disabled=("yara", "carve"))))

    assert {key for key, item in items.items() if item["unavailable_reason"] == "disabled"} == {
        *{(tool.name, "analysis") for tool in CATALOG if tool.config_section == "yara"},
        ("carve.range", "derivation"),
    }
    memory = [item for key, item in items.items() if key[0].startswith("windows.") or key[0].startswith(("string_mappings.", "pe_headers."))]
    assert memory
    assert all(item["unavailable_reason"] == "tool_not_configured" for item in memory)


def test_the_answer_is_the_one_acceptance_gives(tmp_path: Path) -> None:
    """YRS-017: a tool listed unavailable is refused with ``E_ADHOC_TOOL_UNAVAILABLE`` when it is requested, and an available one is not."""
    tools = {key: path for key, path in ALL_TOOLS.items() if key not in {"capa", "volatility3"}}
    context = _server(tmp_path, tools=tools, disabled=("floss",))
    arguments = {"case_id": "no-such-case", "host_id": "h", "artifact_id": "a", "args": {}}

    for tool in CATALOG:
        start = START_MEMORY_PLUGIN_TOOL if tool.kind == ANALYSIS else START_ADHOC_DERIVATION_TOOL
        listed = _by_tool(_list(context, tool=tool.name))[tool.name, "analysis" if tool.kind == ANALYSIS else "derivation"]
        with pytest.raises(ToolFailure) as refused:
            start.handler(context, {**arguments, "tool": tool.name})
        assert (refused.value.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE") == (not listed["available"]), tool.name


# --- rule sets ------------------------------------------------------------------------------------------------------------


def _rule_sets(result: dict[str, Any]) -> list[dict[str, Any]]:
    return _by_tool(result)["yara_x.scan", "analysis"]["rule_sets"]


def test_the_rule_sets_are_the_forge_packages_when_installed_and_the_operators(tmp_path: Path) -> None:
    """YRS-017: the Forge names carry the release and ``source: yara_forge`` only when ``tools.yara_forge`` is set; the operator's carry ``source: operator`` and no version."""
    present = tmp_path / "one.yar"
    present.write_text(RULES, encoding="utf-8")
    gone = tmp_path / "two.yar"
    sets = {"one": str(present), "two": str(gone)}

    without = _rule_sets(_list(_server(tmp_path, rule_sets=sets)))
    with_forge = _rule_sets(_list(_server(tmp_path, forge=_forge(tmp_path), rule_sets=sets)))

    assert without == [
        {"name": "one", "source": "operator", "version": None, "available": True},
        {"name": "two", "source": "operator", "version": None, "available": False},
    ]
    assert with_forge == [
        *(
            {"name": f"forge-{package}", "source": "yara_forge", "version": "20261115", "available": True}
            for package in yara_rule_sets.FORGE_PACKAGES
        ),
        *without,
    ]


def test_a_forge_package_whose_file_is_gone_and_a_directory_without_rules_are_listed_unavailable(tmp_path: Path) -> None:
    """YRS-017: the check is the one acceptance makes: a rule file there, or a directory with a ``.yar`` or ``.yara`` file."""
    forge = _forge(tmp_path)
    yara_rule_sets.forge_rule_file(forge, "full").unlink()
    empty, filled = tmp_path / "empty", tmp_path / "filled"
    empty.mkdir()
    (empty / "notes.txt").write_text("not a rule", encoding="utf-8")
    (filled / "deep").mkdir(parents=True)
    (filled / "deep" / "a.yara").write_text(RULES, encoding="utf-8")

    listed = {
        item["name"]: item["available"]
        for item in _rule_sets(_list(_server(tmp_path, forge=forge, rule_sets={"empty": str(empty), "filled": str(filled)})))
    }

    assert listed == {"forge-core": True, "forge-extended": True, "forge-full": False, "empty": False, "filled": True}


# --- the input -----------------------------------------------------------------------------------------------------------


def test_kind_and_tool_narrow_the_list_and_an_unknown_name_is_refused_by_the_schema(tmp_path: Path) -> None:
    """YRS-017: ``kind``, ``tool``, both; a name outside the catalog is a protocol error from the input schema."""
    context = _server(tmp_path)

    derivation = _list(context, kind="derivation")
    memmap = _list(context, tool="windows.memmap.Memmap")
    one = _list(context, kind="derivation", tool="windows.memmap.Memmap")

    assert {item["kind"] for item in derivation["items"]} == {"derivation"}
    assert [item["kind"] for item in memmap["items"]] == ["analysis", "derivation"]
    assert [(item["tool"], item["kind"]) for item in one["items"]] == [("windows.memmap.Memmap", "derivation")]
    assert _list(context, kind="derivation", tool="yara_x.scan")["items"] == []
    for arguments in ({"tool": "no.such.Tool"}, {"kind": "both"}):
        with pytest.raises(MCPError):
            check_input_schema(LIST_ADHOC_TOOLS_TOOL, arguments)
    # It is not a call about a case: ``case_id`` is a parameter it does not have.
    with pytest.raises(ToolFailure) as unknown:
        check_known_parameters(LIST_ADHOC_TOOLS_TOOL, {"case_id": "c1"})
    assert unknown.value.error_object.error_code == "E_QUERY_INVALID_PARAM"


# --- what it never does -----------------------------------------------------------------------------------------------------


def test_it_starts_no_program_writes_no_record_and_is_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-017 / AHM-019: no process is started, there is no audit entry, and the annotations say read-only; the server lists 30 tools."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a program was started")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    context = _server(tmp_path, forge=_forge(tmp_path))
    before = sorted(str(path) for path in tmp_path.rglob("*"))

    _list(context)

    assert sorted(str(path) for path in tmp_path.rglob("*")) == before
    assert LIST_ADHOC_TOOLS_TOOL.audit is None
    annotations = LIST_ADHOC_TOOLS_TOOL.annotations
    assert (annotations.read_only_hint, annotations.idempotent_hint, annotations.destructive_hint, annotations.open_world_hint) == (
        True,
        True,
        False,
        False,
    )
    assert len(TOOLS) == 30
    assert "case_id" not in LIST_ADHOC_TOOLS_TOOL.properties


def test_usage_and_result_notes_come_only_when_a_tool_is_named(tmp_path: Path) -> None:
    """TDN-010: all the tools' texts together are too long for one response."""
    context = _server(tmp_path)

    everything = _list(context)["items"]
    (yara,) = _list(context, tool="windows.vadyarascan.VadYaraScan")["items"]
    (die,) = _list(context, tool="die.scan")["items"]

    assert not any("usage" in item or "result_notes" in item for item in everything)
    assert "yara_string" in yara["usage"]
    assert "1 GiB" in yara["result_notes"]
    assert die["usage"]
    assert "result_notes" not in die
