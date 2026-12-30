# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The server framework against docs/mcp/ and docs/design/14-quality-and-ops.md 14.8.

Covers the tool-definition checks (MCPT-002, 007-010), the protocol-compatibility checks
(PROTO-002 to 005; PROTO-001 is in test_packaging_metadata), the input-validation boundary
(VAL-001 to 007) and the discovery tools' part of the tool contract matrix (CTM-001 to 006).
The contract text is parsed out of the chapters rather than restated, so a chapter edit that
the implementation does not follow fails here and not in a client.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import anyio
import pytest
from jsonschema import Draft202012Validator
from mcp import types
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp.types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS

from atoami.core.operation_log import append_operation_accepted, record_case_operation
from atoami.mcp.errors import ERROR_CODES, ToolFailure
from atoami.mcp.server import SERVER_NAME, TOOLS, build_server
from atoami.mcp.tools import TOOL_ORDER
from atoami.version import get_version
from tests.mcp_harness import call_tool, error, host_entry, make_context, ok, with_client, write_case, write_store

DOCS = Path(__file__).resolve().parents[1] / "docs" / "mcp"
CATALOG = (DOCS / "07-tool-catalog.md").read_text(encoding="utf-8")
ERROR_MODEL = (DOCS / "03-error-model.md").read_text(encoding="utf-8")

BASE_REVISION = "2026-07-28"
PAGED = {
    "list_cases",
    "list_hosts",
    "list_artifacts",
    "list_adhoc_jobs",
    "query_records",
    "query_by_intent",
    "summarize_records",
    "search_strings",
    "list_compressed_store_owners",
    "get_investigation_record",
}

#: Arguments that make each implemented tool succeed against the ``populated`` fixture.
ARGUMENTS = {
    "get_investigation_guide": {"topic": "overview"},
    "list_hosts": {"case_id": "IR-1"},
    "list_artifacts": {"case_id": "IR-1", "host_id": "DC01"},
    "query_records": {"case_id": "IR-1", "capability": "event_timeline"},
    "query_by_intent": {"case_id": "IR-1", "intent": "program_execution"},
    "summarize_records": {"case_id": "IR-1", "capability": "event_timeline", "group_by": ["level"]},
    # A range needs no ripgrep, which these tests do not have configured.
    "search_strings": {"case_id": "IR-1", "host_id": "DC01", "artifact_id": "evtx-001", "path": "mem.raw", "offset_from": 0, "offset_to": 9},
    "list_compressed_store_owners": {
        "case_id": "IR-1",
        "host_id": "DC01",
        "artifact_id": "evtx-001",
        "path": "mem.raw",
        "store_id": "20261201T000000Z-1-0123abcd",
        "offsets": [0],
    },
    "list_memory_region_coverage": {"case_id": "IR-1", "host_id": "DC01", "artifact_id": "evtx-001", "pid": [4]},
    "list_adhoc_jobs": {"case_id": "IR-1"},
    "read_rdp_cache_sheet": {"case_id": "IR-1", "host_id": "DC01", "artifact_id": "evtx-001", "sheet": "sheets-x/000-00000"},
    "get_case_status": {"case_id": "IR-1"},
    "get_operation_status": {"case_id": "IR-1", "operation_ids": ["01JBRSERVER"], "wait_seconds": 0},
    "record_investigation": {
        "case_id": "IR-1",
        "investigation_id": "inv-1",
        "update_id": "u1",
        "kind": "draft",
        "base": 0,
        "ops": [{"op": "open_investigation", "title": "contract test"}],
    },
    "get_investigation_record": {"case_id": "IR-1", "view": "investigations"},
}


def _section(text: str, heading: str) -> str:
    """The body of the section that starts at ``heading`` (a full heading line) up to the next heading of the same or higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    match = re.search(rf"^{re.escape(heading)}$(.*?)(?=^#{{1,{level}}} |\Z)", text, re.MULTILINE | re.DOTALL)
    assert match, f"{heading!r} not found"
    return match.group(1)


def _tool_sections() -> str:
    """Every published tool's own section: discovery, retrieval, evidence, support, then the status and submission tools."""
    return CATALOG[CATALOG.index("## 発見系ツール") : CATALOG.index("## 監査記録")]


def _table_rows(section: str, header_prefix: str) -> list[list[str]]:
    lines = section.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(header_prefix))
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def _names(cell: str) -> list[str]:
    return re.findall(r"`([a-z_]+)`", cell)


@pytest.fixture
def context(tmp_path: Path):
    return make_context(tmp_path / "cases")


@pytest.fixture
def populated(tmp_path: Path):
    """A context whose cases directory holds one case with one host and one artifact."""
    cases_dir = tmp_path / "cases"
    host = host_entry("DC01", artifacts=(("evtx-001", "evtx_dir"),))
    # ``search_strings`` covers an artifact whose files are there, and reads the TSV a ``binary_strings`` row points at.
    (tmp_path / "evidence").mkdir()
    host["artifacts"][0]["path"] = str(tmp_path / "evidence")
    case_dir = write_case(cases_dir, "IR-1", hosts=[host])
    tsv = b"00000000000000000005\tASCII\tneedle\n"
    (case_dir / "DC01" / "evtx-001" / "binary_strings" / "raw" / "pstrings").mkdir(parents=True)
    (case_dir / "DC01" / "evtx-001" / "binary_strings" / "raw" / "pstrings" / "01-mem.raw.tsv").write_bytes(tsv)
    # And the compression-store strings of the same file, with the owners table ``list_compressed_store_owners`` reads.
    store_tsv = b"00000000000000000000\tASCII\tstored\n"
    owners = b"00000000000000000000\t4\t4096\tSystem\n"
    (case_dir / "DC01" / "evtx-001" / "binary_strings" / "raw" / "pstrings" / "02-mem.raw.20261201T000000Z-1-0123abcd.tsv").write_bytes(store_tsv)
    (case_dir / "DC01" / "evtx-001" / "binary_strings" / "raw" / "pstrings" / "02-mem.raw.20261201T000000Z-1-0123abcd.owners.tsv").write_bytes(owners)
    # ``read_rdp_cache_sheet`` returns the sheet a ``rdp_cache_tiles`` row points at, after checking its hash.
    sheets = case_dir / "DC01" / "evtx-001" / "rdp_cache_tiles" / "raw" / "juntei" / "sheets-x"
    sheets.mkdir(parents=True)
    (sheets / "000-00000.rtl.png").write_bytes(b"png")
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "rdp_cache_tiles",
        [{"tile_index": 0, "sheet": "sheets-x/000-00000", "sheet_rtl_sha256": hashlib.sha256(b"png").hexdigest(), "source_file": "Cache0000.bin"}],
    )
    # ``list_memory_region_coverage`` reads the regions of a stored ``vol_windows_vadinfo``.
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "vol_windows_vadinfo",
        [{"pid": 4, "process": "System", "start_vpn": "0x1000", "end_vpn": "0x1fff", "protection": "PAGE_EXECUTE_READWRITE", "private_memory": 1}],
    )
    write_store(
        case_dir,
        "DC01",
        "evtx-001",
        "binary_strings",
        [
            {"file": "mem.raw", "raw_file": "raw/pstrings/01-mem.raw.tsv", "raw_size": len(tsv), "string_count": 1},
            {
                "file": "mem.raw",
                "offset_space": "compressed_store",
                "raw_file": "raw/pstrings/02-mem.raw.20261201T000000Z-1-0123abcd.tsv",
                "raw_size": len(store_tsv),
                "string_count": 1,
                "owners_file": "raw/pstrings/02-mem.raw.20261201T000000Z-1-0123abcd.owners.tsv",
                "owners_size": len(owners),
            },
        ],
    )
    # ``get_operation_status`` answers only for an operation that was accepted.
    append_operation_accepted(case_dir=case_dir, case_id="IR-1", operation="run", operation_id="01JBRSERVER", actor_username="alice")
    record_case_operation(
        case_dir=case_dir,
        case_id="IR-1",
        event_type="case_run_complete",
        result_status="success",
        actor_username="alice",
        actor_origin="mcp_stdio",
        operation_id="01JBRSERVER",
        message="case run completed",
    )
    return make_context(cases_dir)


#: Tools that start or stop work, or need real evidence files or an accepted job on disk. The loops that call every tool with ``ARGUMENTS`` skip them --
#: calling one starts (or refuses to start) a real operation -- and ``test_mcp_operations.py`` / ``test_mcp_adhoc_memory.py`` cover their results, schemas and trust marks.
STATE_CHANGING = {
    "start_analysis",
    "start_extraction",
    "start_verification",
    "cancel_analysis",
    "list_evidence_files",
    "read_evidence_file",
    "query_registry_adhoc",
    "start_adhoc_analysis",
    "start_adhoc_derivation",
    "start_indicator_search",
    "get_adhoc_result",
}


def _callable_tools(context):
    return [tool for tool in _list_tools(context) if tool.name not in STATE_CHANGING]


def _list_tools(context):
    async def scenario(client):
        return (await client.list_tools()).tools

    return with_client(context, scenario)


# --- tool definitions ------------------------------------------------------------------


def test_the_tool_order_is_the_catalogs_table_order() -> None:
    rows = _table_rows(_section(CATALOG, "## ツール一覧"), "| ツール名")
    assert [_names(row[0])[0] for row in rows] == list(TOOL_ORDER)


def test_tools_list_returns_the_implemented_tools_in_catalog_order(context) -> None:
    """MCPT-007."""
    names = [tool.name for tool in _list_tools(context)]
    assert names == [name for name in TOOL_ORDER if name in names]
    assert names == [spec.name for spec in TOOLS]


def test_every_listed_tool_is_in_the_catalog(context) -> None:
    """MCPT-001, as far as it can hold before the last slice: nothing is listed that the catalog does not define."""
    assert {tool.name for tool in _list_tools(context)} <= set(TOOL_ORDER)


def test_annotations_match_the_catalogs_table(context) -> None:
    """MCPT-002."""
    rows = _table_rows(_section(CATALOG, "## アノテーション方針"), "| ツール ")
    expected: dict[str, tuple[bool, bool, bool, bool]] = {}
    for row in rows:
        values = tuple(cell.strip("*`") == "true" for cell in row[1:5])
        for name in _names(row[0]):
            expected[name] = values  # type: ignore[assignment]
    for tool in _list_tools(context):
        annotations = tool.annotations
        assert annotations is not None
        actual = (annotations.read_only_hint, annotations.idempotent_hint, annotations.destructive_hint, annotations.open_world_hint)
        assert actual == expected[tool.name], tool.name


def test_descriptions_are_the_catalogs_strings(context) -> None:
    for tool in _list_tools(context):
        body = _section(_tool_sections(), f"### `{tool.name}`")
        quoted = "\n".join(line.removeprefix("> ") for line in body.splitlines() if line.startswith(">"))
        assert tool.description == quoted, tool.name


def test_the_tool_set_is_static_and_does_not_declare_list_changed(context) -> None:
    async def scenario(client):
        return client.server_capabilities

    capabilities = with_client(context, scenario)
    assert capabilities.tools is not None
    assert not capabilities.tools.list_changed


def test_every_tool_declares_an_output_schema_and_results_conform(populated) -> None:
    """MCPT-008."""
    for tool in _callable_tools(populated):
        assert tool.output_schema is not None, tool.name
        result = call_tool(populated, tool.name, ARGUMENTS.get(tool.name))
        assert not result.is_error, (tool.name, result.structured_content)
        Draft202012Validator(tool.output_schema).validate(result.structured_content)
    for name, arguments in (("list_hosts", {"case_id": "missing"}), ("list_cases", {"limit": 0})):
        failed = call_tool(populated, name, arguments)
        assert failed.is_error
        assert failed.structured_content is None, name


def test_text_content_is_the_same_json_as_structured_content(populated) -> None:
    """MCPT-009, for success results."""
    for name, arguments in (("list_cases", {}), ("list_hosts", {"case_id": "IR-1"})):
        result = call_tool(populated, name, arguments)
        assert len(result.content) == 1
        assert json.loads(result.content[0].text) == result.structured_content


def test_tool_errors_are_error_objects_with_defined_codes(populated) -> None:
    """MCPT-010."""
    for name, arguments in (("list_hosts", {"case_id": "missing"}), ("list_cases", {"nonsense": 1}), ("list_cases", {"limit": 0})):
        result = call_tool(populated, name, arguments)
        assert result.is_error
        assert result.structured_content is None
        assert len(result.content) == 1
        assert isinstance(result.content[0], types.TextContent)
        body = json.loads(result.content[0].text)
        assert body == error(populated, name, arguments)
        assert set(body) == {"error_code", "message", "details"}
        assert body["error_code"] in ERROR_CODES


def test_the_error_vocabulary_is_the_error_models() -> None:
    documented = set(re.findall(r"^\| `(E_[A-Z_]+)`", ERROR_MODEL.split("## 警告コード")[0], re.MULTILINE))
    assert documented == ERROR_CODES


def test_an_undefined_error_code_cannot_be_raised() -> None:
    with pytest.raises(ValueError, match="not an error code"):
        ToolFailure(error_code="E_NOT_IN_THE_CHAPTER", message="x")


# --- protocol compatibility --------------------------------------------------------------


def test_the_sdk_serves_the_base_revision() -> None:
    """PROTO-002: the SDK's own claim is the source, and the base revision is in it."""
    assert BASE_REVISION in MODERN_PROTOCOL_VERSIONS


def test_a_base_revision_client_gets_the_server_name_and_version(context) -> None:
    """PROTO-003."""

    async def scenario(client):
        return client.protocol_version, client.server_info

    revision, info = with_client(context, scenario)
    assert revision == BASE_REVISION
    assert (info.name, info.version) == (SERVER_NAME, get_version())


def test_a_legacy_client_gets_the_same_name_and_version(context) -> None:
    """PROTO-004."""

    async def scenario(client):
        return client.protocol_version, client.server_info

    revision, info = with_client(context, scenario, mode="legacy")
    assert revision in HANDSHAKE_PROTOCOL_VERSIONS
    assert (info.name, info.version) == (SERVER_NAME, get_version())


def _raw_exchange(context, request: types.JSONRPCRequest) -> types.JSONRPCResponse | types.JSONRPCError:
    async def run():
        server = build_server(context)
        async with (
            create_client_server_memory_streams() as ((client_read, client_write), (server_read, server_write)),
            anyio.create_task_group() as tasks,
        ):
            tasks.start_soon(lambda: server.run(server_read, server_write, server.create_initialization_options()))
            await client_write.send(SessionMessage(request))
            reply = (await client_read.receive()).message
            tasks.cancel_scope.cancel()
            return reply

    return anyio.run(run)


def test_an_unsupported_revision_is_refused_by_the_sdk_without_a_fallback(context) -> None:
    """PROTO-005: the refusal is the SDK's -32022 naming what the SDK serves; the server adds no revision logic."""
    meta = {"io.modelcontextprotocol/protocolVersion": "2099-01-01", "io.modelcontextprotocol/clientCapabilities": {}}
    reply = _raw_exchange(context, types.JSONRPCRequest(jsonrpc="2.0", id=1, method="tools/list", params={"_meta": meta}))
    assert isinstance(reply, types.JSONRPCError)
    assert reply.error.code == types.UNSUPPORTED_PROTOCOL_VERSION
    assert reply.error.data["supported"] == list(MODERN_PROTOCOL_VERSIONS)
    assert reply.error.data["requested"] == "2099-01-01"


# --- input validation boundary ------------------------------------------------------------


def _protocol_error(context, name: str, arguments: dict) -> MCPError:
    async def scenario(client):
        with pytest.raises(MCPError) as caught:
            await client.call_tool(name, arguments)
        return caught.value

    return with_client(context, scenario)


def test_a_status_filter_the_schema_rejects_fails_as_a_protocol_error(populated) -> None:
    """BRF-012: an empty array, a duplicate and a state outside the vocabulary are refused by the input schema (ADR-0182)."""
    for status in ([], ["failed", "failed"], ["broken"]):
        assert _protocol_error(populated, "get_case_status", {"case_id": "IR-1", "status": status}).code == types.INVALID_PARAMS, status


def test_what_the_schema_declares_fails_as_a_protocol_error(populated) -> None:
    """VAL-001 (type), VAL-002 (enum), VAL-003 (missing required)."""
    for name, arguments in (
        ("list_cases", {"limit": "20"}),
        ("list_artifacts", {"case_id": "IR-1", "host_id": "DC01", "type": "sideways"}),
        ("list_hosts", {}),
    ):
        assert _protocol_error(populated, name, arguments).code == types.INVALID_PARAMS, (name, arguments)


def test_an_unknown_parameter_is_a_tool_error_naming_the_valid_ones(populated) -> None:
    """VAL-004."""
    body = error(populated, "list_capabilities", {"capabilty": "event_timeline"})
    assert body["error_code"] == "E_QUERY_INVALID_PARAM"
    assert body["details"]["unknown_parameters"] == ["capabilty"]
    assert body["details"]["valid_parameters"] == ["case_id", "capability"]


def test_a_limit_outside_the_configured_range_is_a_tool_error(populated) -> None:
    """VAL-005."""
    for limit in (0, -1, populated.mcp_config.mcp.query.max_limit + 1):
        body = error(populated, "list_cases", {"limit": limit})
        assert body["error_code"] == "E_QUERY_INVALID_PARAM"
        assert body["details"]["field"] == "limit"


def test_an_unknown_tool_is_a_protocol_error(populated) -> None:
    assert _protocol_error(populated, "no_such_tool", {}).code == types.INVALID_PARAMS


def test_no_input_schema_declares_additional_properties_false(context) -> None:
    """VAL-006."""
    for tool in _list_tools(context):
        assert tool.input_schema.get("additionalProperties") is not False, tool.name


def test_input_schemas_match_the_catalogs_input_tables(context) -> None:
    """VAL-007: names, order and required/optional, taken from each tool's input table."""
    for tool in _list_tools(context):
        body = _section(_tool_sections(), f"### `{tool.name}`")
        if "| 入力 " not in body:
            assert tool.input_schema["properties"] == {}, tool.name
            continue
        rows = _table_rows(body, "| 入力 ")
        assert list(tool.input_schema["properties"]) == [name for row in rows for name in _names(row[0])], tool.name
        required = [_names(row[0])[0] for row in rows if row[2] == "必須"]
        assert tool.input_schema.get("required", []) == required, tool.name


# --- tool contract matrix (discovery tools) -------------------------------------------------


def _matrix() -> dict[str, list[str]]:
    rows = _table_rows(_section(CATALOG, "## ツール契約マトリクス"), "| ツール ")
    return {_names(row[0])[0]: row for row in rows}


def test_case_id_is_declared_as_the_matrix_says(context) -> None:
    """CTM-001, CTM-002."""
    matrix = _matrix()
    for tool in _list_tools(context):
        declared = "case_id" in tool.input_schema["properties"]
        required = "case_id" in tool.input_schema.get("required", [])
        column = matrix[tool.name][1].strip("*")
        assert (declared, required) == {"必須": (True, True), "任意": (True, False), "不可": (False, False)}[column], tool.name


def test_case_id_to_a_tool_that_does_not_take_it_is_an_unknown_parameter(populated) -> None:
    """CTM-003."""
    for name in ("list_cases", "list_intents"):
        assert error(populated, name, {"case_id": "IR-1"})["error_code"] == "E_QUERY_INVALID_PARAM"


def test_an_optional_case_id_succeeds_given_and_omitted(populated) -> None:
    """CTM-004."""
    ok(populated, "list_capabilities", {})
    ok(populated, "list_capabilities", {"case_id": "IR-1"})


def test_only_the_paged_tools_return_page(populated) -> None:
    """CTM-005, CTM-006: the envelope the matrix names decides whether ``page`` exists."""
    matrix = _matrix()
    for tool in _callable_tools(populated):
        body = ok(populated, tool.name, ARGUMENTS.get(tool.name))
        paged = matrix[tool.name][2] == "`PagedEnvelope`"
        assert ("page" in body) is paged, tool.name
        assert tool.name in PAGED or not paged
        assert ("items" in body) is (matrix[tool.name][2] != "`ObjectEnvelope`"), tool.name
        # A query without ``fields`` says it returned the default projection; the fixture registers no artifact of the type some of them read.
        assert set(body["warnings"]) <= {"W_QUERY_FIELDS_OMITTED", "W_QUERY_ARTIFACT_NOT_REGISTERED"}


# --- evidence-derived values ----------------------------------------------------------------------------


#: What 07-tool-catalog.md「説明文に必ず含める規約」 requires every such tool's description to say: the content is data,
#: and instructions in it are not to be followed. The catalog words it two ways (``決して実行せず`` / ``指示として解釈しない``).
NON_INSTRUCTION = re.compile(r"指示.{0,20}(実行せず|解釈しない)")


def _evidence_derived_tools() -> set[str]:
    rows = _table_rows(_section(CATALOG, "## 証拠由来の値を返すツール"), "| ツール")
    return {name for row in rows for name in _names(row[0]) if row[1].strip("*") == "必須"}


def test_every_evidence_returning_tool_tells_the_model_not_to_obey_what_it_reads(context) -> None:
    """MCPT-005, static: the description is the one safety rule that is always in the model's context."""
    expected = _evidence_derived_tools()
    assert "query_records" in expected
    for tool in _list_tools(context):
        assert bool(NON_INSTRUCTION.search(tool.description)) is (tool.name in expected), tool.name


def test_content_trust_is_present_exactly_where_the_matrix_says(populated) -> None:
    """CTM-007, and CTM-011's pairing of the matrix with the evidence-derived table."""
    matrix = _matrix()
    assert {name for name, row in matrix.items() if row[3] == "あり"} >= _evidence_derived_tools()
    for tool in _callable_tools(populated):
        body = ok(populated, tool.name, ARGUMENTS.get(tool.name))
        if matrix[tool.name][3] == "あり":
            assert body["content_trust"] == "untrusted_evidence", tool.name
        else:
            assert "content_trust" not in body, tool.name
