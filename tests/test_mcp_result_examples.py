# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Every documented MCP result example validates against the contract it documents.

docs/mcp/07-tool-catalog.md makes the envelope components and the per-tool contract
matrix authoritative, and docs/mcp/08-capability-query-profile.md (through
atoami/mcp/query_profile.py) decides which fields a record can carry. The
result examples in chapters 02, 04, 06 and 07 are what a client author copies and what a
server author reads as the expected shape, and nothing at run time compares them with
either source: an example that omits ``warnings[]`` or names a field the profile does not
define is wrong only on paper, until a server built from the profile cannot emit it and
a client built from the example asks for a field the schema rejects. That is the drift
this file exists to refuse (docs/design/14-quality-and-ops.md 14.8「契約例の実行可能性」).

Every ```json block in those chapters is attributed to a tool -- in chapter 04 by the
``tool:`` call it answers, elsewhere by the heading it sits under -- and checked against
the envelope the matrix declares for that tool, the ``content_trust`` column, the warning
vocabulary, and, for the record-returning tools, the Capability profile. A block that
cannot be attributed fails the test rather than being skipped, so a new example cannot
arrive unchecked.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from atoami.config import load_mcp_config
from atoami.mcp.envelopes import ENVELOPES
from atoami.mcp.query_profile import (
    PROVENANCE_FIELDS,
    SOURCE_COVERAGE,
    query_profile,
)
from atoami.runners.time_kind_meanings import time_kinds
from atoami.vocabulary import Capability

DOCS = Path(__file__).resolve().parents[1] / "docs" / "mcp"
QUERY_CONTRACT = DOCS / "02-query-contract.md"
ERROR_MODEL = DOCS / "03-error-model.md"
EXAMPLES = DOCS / "04-examples.md"
EVIDENCE_ACCESS = DOCS / "06-evidence-access.md"
CATALOG = DOCS / "07-tool-catalog.md"

MATRIX_SECTION = "## ツール契約マトリクス"
MATRIX_APPLIED_MARK = "あり"

#: Result examples that sit under a heading rather than after a ``tool:`` call. The value
#: is the tool the example belongs to; ``_heading_examples`` also asserts that these are
#: the only ```json blocks in the chapter, so an example added elsewhere is noticed.
HEADING_EXAMPLES: dict[Path, dict[str, str]] = {
    QUERY_CONTRACT: {
        "### 件数のみの取得": "query_records",
        "## `list_capabilities`の結果契約": "list_capabilities",
        "## `query_records`の結果形状": "query_records",
        "### 結果形状": "query_by_intent",
    },
    EVIDENCE_ACCESS: {
        "### `list_evidence_files`": "list_evidence_files",
        "#### ダンプ由来（`dump`）": "list_evidence_files",  # noqa: RUF001 -- the heading is the chapter's own Japanese title
        "### `read_evidence_file`": "read_evidence_file",
        "### `search_strings`": "search_strings",
        "### `query_registry_adhoc`": "query_registry_adhoc",
        "#### 結果の取得": "get_adhoc_result",
    },
    CATALOG: {
        "### `get_investigation_guide`": "get_investigation_guide",
        "### `get_operation_status`": "get_operation_status",
    },
}

#: The component definitions in the catalog are examples of the components themselves.
COMPONENT_EXAMPLES = {"`ListEnvelope`:": "ListEnvelope", "`PagedEnvelope`:": "PagedEnvelope"}

#: The only derived value an example may return partially, and only in ``list_capabilities``
#: (docs/mcp/02-query-contract.md「`list_capabilities`の結果契約」).
CAPABILITY_ITEM_KEYS = {
    "capability",
    "schema_version",
    "time_field",
    "evidence_derived",
    "sources",
    "fields",
    "default_fields",
    "time_kinds",
    "adhoc",
}
CAPABILITY_ITEM_OPTIONAL_KEYS = {"filterable"}

#: A derived, per-record value rather than a column, so it is not in ``fields``
#: (docs/mcp/02-query-contract.md「欠落の可視化」).
DERIVED_RECORD_KEYS = {"files_loaded_total", "_truncated", "_ref"}

_FENCE = re.compile(r"^```(\w*)\n(.*?)\n```$", re.MULTILINE | re.DOTALL)


@dataclass(frozen=True)
class Fence:
    lang: str
    line: int
    body: str


@dataclass
class Call:
    tool: str
    input: dict[str, object]
    line: int
    result: dict[str, object] | None = None


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _fences(text: str) -> list[Fence]:
    return [Fence(m.group(1), text.count("\n", 0, m.start()) + 1, m.group(2)) for m in _FENCE.finditer(text)]


def _load(fence: Fence) -> dict[str, object]:
    """Parse one ```json block as the single object a result is; anything else is not a result."""
    try:
        loaded = json.loads(fence.body)
    except json.JSONDecodeError as exc:
        msg = f"json block at line {fence.line} is not one JSON document (mark an input fragment as text): {exc}"
        raise AssertionError(msg) from exc
    assert isinstance(loaded, dict), f"json block at line {fence.line} is not an object"
    return loaded


def _table_rows(text: str, start: str) -> list[list[str]]:
    """Return the cells of the first GFM table that follows ``start``."""
    body = text[text.index(start) + len(start) :]
    rows: list[list[str]] = []
    for line in body.splitlines()[1:]:
        stripped = line.strip()
        if not stripped.startswith("|"):
            if rows:
                break
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= {"-", ":"} for cell in cells):
            continue
        rows.append(cells)
    return rows


def _code_spans(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def _matrix() -> dict[str, tuple[str, bool]]:
    """Map each tool to (envelope component, content_trust required) from the matrix."""
    rows = _table_rows(_read(CATALOG), MATRIX_SECTION)[1:]
    return {_code_spans(cells[0])[0]: (_code_spans(cells[2])[0], cells[3] == MATRIX_APPLIED_MARK) for cells in rows}


def _defined_codes(prefix: str) -> set[str]:
    """Return every ``E_*`` / ``W_*`` code the error model defines in a table row."""
    codes: set[str] = set()
    for line in _read(ERROR_MODEL).splitlines():
        if line.startswith(f"| `{prefix}"):
            codes.add(_code_spans(line)[0])
    return codes


MATRIX = _matrix()
ERROR_CODES = _defined_codes("E_")
WARNING_CODES = _defined_codes("W_")
PRIMARY_SOURCE = {capability.value: source for capability, source in load_mcp_config(Path("config/mcp.yaml")).mcp.primary_source.items()}
KNOWN_CAPABILITIES = {member.value for member in Capability}


def _declared_sources(capability: str) -> set[str]:
    return {source for (declared, source) in SOURCE_COVERAGE if declared == capability}


def _capabilities_of(source: str) -> set[str]:
    return {capability for (capability, declared) in SOURCE_COVERAGE if declared == source}


# ---------------------------------------------------------------------------
# Attribution
# ---------------------------------------------------------------------------


def _calls(text: str) -> list[Call]:
    """Pair every ```json block in chapter 04 with the ``tool:`` call it answers.

    A ```text block that opens with ``tool:`` starts a call; the next ```json block is its
    result. A json block with no open call, or a second json block for the same call, has
    no tool to be checked against and fails here instead of going unchecked.
    """
    calls: list[Call] = []
    for fence in _fences(text):
        if fence.lang == "text" and fence.body.startswith("tool: "):
            header, _, payload = fence.body.partition("\n")
            calls.append(Call(header.removeprefix("tool: ").strip(), json.loads(payload), fence.line))
        elif fence.lang == "json":
            assert calls, f"json block at line {fence.line} answers no call"
            assert calls[-1].result is None, f"json block at line {fence.line} is a second result for the call at line {calls[-1].line}"
            calls[-1].result = _load(fence)
    return calls


def _heading_examples(path: Path) -> list[tuple[str, int, dict[str, object]]]:
    """Return (tool, line, example) for every registered heading, and nothing else is a json block."""
    text = _read(path)
    fences = [fence for fence in _fences(text) if fence.lang == "json"]
    registered = HEADING_EXAMPLES[path]
    component_blocks = len(COMPONENT_EXAMPLES) if path == CATALOG else 0
    assert len(fences) == len(registered) + component_blocks, (
        f"{path.name} has {len(fences)} json blocks but {len(registered) + component_blocks} are registered"
    )
    examples: list[tuple[str, int, dict[str, object]]] = []
    for heading, tool in registered.items():
        start = text.index(heading)
        first = next(fence for fence in fences if text.count("\n", 0, start) + 1 < fence.line)
        examples.append((tool, first.line, _load(first)))
    return examples


def _component_examples() -> list[tuple[str, dict[str, object]]]:
    text = _read(CATALOG)
    examples: list[tuple[str, dict[str, object]]] = []
    for label, component in COMPONENT_EXAMPLES.items():
        start = text.index(label)
        fence = next(f for f in _fences(text) if f.lang == "json" and text.count("\n", 0, start) + 1 < f.line)
        examples.append((component, _load(fence)))
    return examples


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def _resolve_capability(call_input: dict[str, object] | None, sources: set[str]) -> str:
    """The Capability an example is about: from the call when shown, else from its sources."""
    if call_input is not None and "capability" in call_input:
        return str(call_input["capability"])
    candidates = set.intersection(*(_capabilities_of(source) for source in sources))
    assert len(candidates) == 1, f"sources {sorted(sources)} do not identify one Capability: {sorted(candidates)}"
    return candidates.pop()


def _check_envelope(tool: str, result: dict[str, object]) -> None:
    component, trust_required = MATRIX[tool]
    ENVELOPES[component].model_validate(result)
    assert ("page" in result) == (component == "PagedEnvelope"), f"{tool}: page is exclusive to PagedEnvelope"
    assert ("content_trust" in result) == trust_required, f"{tool}: content_trust disagrees with the matrix"
    if trust_required:
        assert result["content_trust"] == "untrusted_evidence"
    unknown = set(result["warnings"]) - WARNING_CODES  # type: ignore[arg-type]
    assert not unknown, f"{tool}: undefined warning codes {sorted(unknown)}"


def _check_record(capability: str, record: dict[str, object]) -> set[str]:
    """Provenance is always present; every other key is a column of the Capability."""
    keys = set(record)
    assert set(PROVENANCE_FIELDS) <= keys, f"{capability}: record lacks provenance {sorted(set(PROVENANCE_FIELDS) - keys)}"
    assert record["_source"] in _declared_sources(capability), f"{capability}: {record['_source']} is not a declared source"
    projected = keys - set(PROVENANCE_FIELDS) - DERIVED_RECORD_KEYS
    unknown = projected - set(query_profile(capability).fields)
    assert not unknown, f"{capability}: record names fields the profile does not define: {sorted(unknown)}"
    return projected


def _check_query_records(result: dict[str, object], call_input: dict[str, object] | None) -> None:
    items = result["items"]
    assert isinstance(items, list)
    page = result["page"]
    assert isinstance(page, dict)
    if "count" in result:
        assert items == [], "a count_only result carries no records"
        breakdown = result["breakdown"]
        assert isinstance(breakdown, dict)
        by_source = breakdown["by_source"]
        assert isinstance(by_source, dict)
        capability = _resolve_capability(call_input, set(by_source))
        assert set(by_source) <= _declared_sources(capability)
        assert breakdown["by_category"] is None or isinstance(breakdown["by_category"], dict)
        # The start cursor is the only thing that binds a later body read to this count
        # (docs/mcp/02-query-contract.md「件数のみの取得」): a count that is returned at all
        # was taken in one generation and always carries it, regardless of the count.
        assert isinstance(page["next_cursor"], str), "a count_only result always carries a start cursor"
        return
    applied = result["applied_fields"]
    assert isinstance(applied, list)
    for record in items:
        assert isinstance(record, dict)
        capability = _resolve_capability(call_input, {str(record["_source"])})
        projected = _check_record(capability, record)
        assert projected - DERIVED_RECORD_KEYS == set(applied), "applied_fields must name exactly the projected columns"
        assert set(applied) <= set(query_profile(capability).fields)


def _check_query_by_intent(result: dict[str, object]) -> None:
    items = result["items"]
    assert isinstance(items, list)
    for item in items:
        assert isinstance(item, dict)
        capability = str(item["capability"])
        assert capability in KNOWN_CAPABILITIES
        record = item["record"]
        assert isinstance(record, dict)
        projected = _check_record(capability, record)
        # fields is not accepted, so the record is always the default projection.
        assert projected == set(query_profile(capability).default_fields), f"{capability}: record is not the default projection"


def _check_list_capabilities(result: dict[str, object]) -> None:
    items = result["items"]
    assert isinstance(items, list)
    for item in items:
        assert isinstance(item, dict)
        keys = set(item)
        assert keys >= CAPABILITY_ITEM_KEYS, f"list_capabilities item lacks {sorted(CAPABILITY_ITEM_KEYS - keys)}"
        assert keys <= CAPABILITY_ITEM_KEYS | CAPABILITY_ITEM_OPTIONAL_KEYS, f"unexpected keys {sorted(keys - CAPABILITY_ITEM_KEYS)}"
        capability = str(item["capability"])
        assert capability in KNOWN_CAPABILITIES
        profile = query_profile(capability)
        assert item["fields"] == list(profile.fields)
        assert item["default_fields"] == list(profile.default_fields)
        assert item["time_field"] == (profile.time_field[0] if profile.time_field else None)
        assert item["evidence_derived"] == profile.evidence_derived
        assert [entry["time_kind"] for entry in item["time_kinds"]] == [entry.time_kind for entry in time_kinds(capability)]
        assert isinstance(item["schema_version"], str)
        assert item["adhoc"] is None or isinstance(item["adhoc"], dict)
        sources = item["sources"]
        assert isinstance(sources, list)
        assert sources, f"{capability}: an item with no sources cannot be read"
        for entry in sources:
            assert isinstance(entry, dict)
            source = str(entry["source"])
            assert entry["coverage"] == SOURCE_COVERAGE[(capability, source)]
            assert entry["primary"] == (PRIMARY_SOURCE.get(capability) == source)
            assert entry["summarizable_fields"] == list(profile.summarizable_fields)
        filterable = item.get("filterable")
        if filterable is not None:
            assert isinstance(filterable, dict)
            for field, operators in filterable.items():
                assert field in profile.fields, f"{capability}: filterable names unknown field {field}"
                assert operators == list(profile.filterable[field]), f"{capability}.{field}: operators differ from the profile"


TOOL_CHECKS = {
    "query_records": _check_query_records,
    "query_by_intent": lambda result, _input: _check_query_by_intent(result),
    "list_capabilities": lambda result, _input: _check_list_capabilities(result),
}


def _check_result(tool: str, result: dict[str, object], call_input: dict[str, object] | None = None) -> None:
    assert tool in MATRIX, f"{tool} is not in the contract matrix"
    _check_envelope(tool, result)
    check = TOOL_CHECKS.get(tool)
    if check is not None:
        check(result, call_input)


#: The tool error object (docs/mcp/03-error-model.md「ツールエラーの形」). A success result
#: may also carry ``error_code`` (``get_operation_status`` reports a terminal code there),
#: so an error is recognised by its complete key set, not by one key.
ERROR_KEYS = {"error_code", "message", "details"}


def _is_error(result: dict[str, object]) -> bool:
    return set(result) <= ERROR_KEYS and isinstance(result.get("error_code"), str)


def _check_error(call: Call, error: dict[str, object]) -> None:
    assert error["error_code"] in ERROR_CODES, f"{call.tool} at line {call.line}: undefined error code {error['error_code']}"
    assert isinstance(error["message"], str)
    details = error.get("details")
    if isinstance(details, dict) and "available_fields" in details:
        capability = str(call.input["capability"])
        assert details["available_fields"] == list(query_profile(capability).fields), "available_fields must be the profile's fields"
    if error["error_code"] == "E_QUERY_INVALID_PARAM" and call.input.get("count_only") is True and "cursor" in call.input:
        # count_only is rejected with either kind of cursor; the details name the
        # parameter to drop and the kind of cursor held so the caller can choose which
        # (docs/mcp/02-query-contract.md「カーソルの種類と受理」, docs/mcp/03-error-model.md).
        assert isinstance(details, dict)
        assert details.get("field") == "count_only"
        assert details.get("cursor_kind") in ("start", "continuation")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def _calls_with_results() -> list[Call]:
    return [call for call in _calls(_read(EXAMPLES)) if call.result is not None]


class TestWalkthroughExamples:
    """docs/mcp/04-examples.md: every result answers a documented call."""

    @pytest.mark.parametrize("call", _calls_with_results(), ids=lambda call: f"{call.tool}@{call.line}")
    def test_result_matches_its_tool_contract(self, call: Call) -> None:
        assert call.result is not None
        if _is_error(call.result):
            _check_error(call, call.result)
        else:
            _check_result(call.tool, call.result, call.input)

    def test_every_call_names_a_published_tool(self) -> None:
        unknown = {call.tool for call in _calls(_read(EXAMPLES))} - set(MATRIX)
        assert not unknown, f"calls to tools outside the contract matrix: {sorted(unknown)}"


def _contract_examples() -> list[pytest.param]:
    return [
        pytest.param(tool, example, id=f"{path.name}:{tool}@{line}") for path in HEADING_EXAMPLES for tool, line, example in _heading_examples(path)
    ]


class TestContractChapterExamples:
    """Chapters 02, 06 and 07: the result shapes each tool section documents."""

    @pytest.mark.parametrize(("tool", "example"), _contract_examples())
    def test_result_matches_its_tool_contract(self, tool: str, example: dict[str, object]) -> None:
        _check_result(tool, example)

    @pytest.mark.parametrize(("component", "example"), _component_examples(), ids=lambda value: value if isinstance(value, str) else "")
    def test_component_definition_validates_against_its_model(self, component: str, example: dict[str, object]) -> None:
        ENVELOPES[component].model_validate(example)
        assert ("page" in example) == (component == "PagedEnvelope")


class TestMatrixNamesDeclaredComponents:
    def test_every_matrix_component_has_a_model(self) -> None:
        unknown = {component for component, _ in MATRIX.values()} - set(ENVELOPES)
        assert not unknown, f"the matrix names components the package does not declare: {sorted(unknown)}"
