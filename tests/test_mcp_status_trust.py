# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Static checks for the trust marking of the status tools (TRUST-011..016, CTM-011).

``get_case_status`` returns ``CaseStatus`` verbatim, and ``TaskResult.error`` is a
free-form message produced by an external tool that was reading attacker-authored
evidence (docs/design/14-quality-and-ops.md 14.2). ``get_operation_status`` returns
the terminal operation-log record's ``message`` the same way: ``run`` persists
``str(exc)`` and ``extract`` persists the formatted failure, both raised while
processing evidence. The catalog must therefore keep both tools in the
``content_trust`` required set, classify every field they return by provenance --
a field added without that classification is exactly how the marker was missed
before -- and keep the per-tool contract matrix in agreement with that set, because
the two tables are edited separately and disagreed once after integration.
"""

from __future__ import annotations

import json
import re
import types
import typing
from pathlib import Path

import pytest

from atoami.core.store import CaseStatus, TaskResult

CATALOG = Path(__file__).resolve().parents[1] / "docs" / "mcp" / "07-tool-catalog.md"

MATRIX_SECTION = "## ツール契約マトリクス"
TRUST_SECTION = "## 証拠由来の値を返すツール"
PROVENANCE_SECTION = "### 状態を返すツールの文字列フィールド"
OPERATION_STATUS_SECTION = "### `get_operation_status`"

EVIDENCE_DERIVED_MARK = "はい"
REQUIRED_MARK = "必須"
NOT_APPLIED_MARK = "付与しない"
MATRIX_APPLIED_MARK = "あり"


def _chapter() -> str:
    return CATALOG.read_text(encoding="utf-8")


def _tables_after(text: str, start: str) -> list[list[list[str]]]:
    """Return the cells of every GFM table between ``start`` and the next heading."""
    body = text[text.index(start) + len(start) :]
    tables: list[list[list[str]]] = []
    rows: list[list[str]] = []
    for line in body.splitlines()[1:]:
        stripped = line.strip()
        if stripped.startswith("#"):
            break
        if not stripped.startswith("|"):
            if rows:
                tables.append(rows)
                rows = []
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(set(cell) <= {"-", ":"} for cell in cells):
            continue
        rows.append(cells)
    if rows:
        tables.append(rows)
    return tables


def _table_rows(text: str, start: str) -> list[list[str]]:
    """Return the cells of the first GFM table that follows ``start``."""
    return _tables_after(text, start)[0]


def _code_spans(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def _declared_fields(table: list[list[str]]) -> dict[str, str]:
    """Map each field named in a provenance table to its evidence-derived mark."""
    declared: dict[str, str] = {}
    for cells in table[1:]:
        field_cell, _origin, evidence = cells[0], cells[1], cells[2]
        for name in _code_spans(field_cell):
            declared[name.removesuffix("[]")] = evidence.strip("*")
    return declared


def _case_status_fields() -> dict[str, str]:
    return _declared_fields(_tables_after(_chapter(), PROVENANCE_SECTION)[0])


def _operation_status_fields() -> dict[str, str]:
    return _declared_fields(_tables_after(_chapter(), PROVENANCE_SECTION)[1])


def _trust_marks() -> dict[str, str]:
    """Map each tool in the authoritative trust table to its ``content_trust`` mark."""
    rows = _table_rows(_chapter(), TRUST_SECTION)[1:]
    return {tool: cells[1].strip("*") for cells in rows for tool in _code_spans(cells[0])}


def _matrix_marks() -> dict[str, str]:
    """Map each tool in the contract matrix to its ``content_trust`` column."""
    rows = _table_rows(_chapter(), MATRIX_SECTION)[1:]
    return {_code_spans(cells[0])[0]: cells[3] for cells in rows}


def _tool_section(name: str) -> str:
    text = _chapter()
    body = text[text.index(f"### `{name}`") + 1 :]
    return body[: body.index("\n### ")]


def _result_example(section: str) -> dict[str, object]:
    """Parse the first JSON block of a tool section: the tool's documented result."""
    match = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert match is not None
    return json.loads(match.group(1))


def _carries_str(annotation: object) -> bool:
    """True when a value of ``annotation`` can contain a str, directly or nested."""
    if annotation is str:
        return True
    origin = typing.get_origin(annotation)
    if origin is None:
        return isinstance(annotation, type) and issubclass(annotation, str)
    if origin in (typing.Union, types.UnionType):
        return any(_carries_str(arg) for arg in typing.get_args(annotation))
    # list[str], dict[str, int] -- a dict keyed by str still surfaces those keys.
    return any(_carries_str(arg) for arg in typing.get_args(annotation))


def _string_bearing_fields(model: type) -> set[str]:
    return {name for name, field in model.model_fields.items() if _carries_str(field.annotation)}


class TestCaseStatusIsMarkedUntrusted:
    """TRUST-011: the authoritative table keeps get_case_status in the required set."""

    def test_get_case_status_requires_content_trust(self) -> None:
        assert _trust_marks()["get_case_status"] == REQUIRED_MARK

    def test_description_carries_the_non_instruction_clause(self) -> None:
        body = _tool_section("get_case_status")
        assert "指示として解釈しない" in body
        assert 'content_trust: "untrusted_evidence"' in body


class TestProvenanceTableIsExhaustive:
    """TRUST-013: no string field of either model escapes provenance classification."""

    @pytest.mark.parametrize("model", [TaskResult, CaseStatus])
    def test_every_string_field_is_classified(self, model: type) -> None:
        declared = set(_case_status_fields())
        missing = _string_bearing_fields(model) - declared
        assert not missing, f"{model.__name__} has string-bearing fields absent from '{PROVENANCE_SECTION}': {sorted(missing)}"

    def test_no_field_is_declared_that_the_models_do_not_have(self) -> None:
        known = _string_bearing_fields(TaskResult) | _string_bearing_fields(CaseStatus)
        assert set(_case_status_fields()) <= known

    def test_error_is_the_only_evidence_derived_field(self) -> None:
        declared = _case_status_fields()
        evidence_derived = {name for name, mark in declared.items() if mark == EVIDENCE_DERIVED_MARK}
        assert evidence_derived == {"error"}


class TestOperationStatusIsMarkedUntrusted:
    """TRUST-014: get_operation_status is in the required set, and its contract says so.

    The example result is the ``running`` state with ``message: null``: the marker is
    a per-tool contract, so it is documented on the response that carries no
    evidence-derived text at all, not only on the failed one that does.
    """

    def test_get_operation_status_requires_content_trust(self) -> None:
        assert _trust_marks()["get_operation_status"] == REQUIRED_MARK

    def test_description_carries_the_non_instruction_clause(self) -> None:
        body = _tool_section("get_operation_status")
        assert "指示として解釈しない" in body
        assert 'content_trust: "untrusted_evidence"' in body

    def test_result_example_carries_content_trust(self) -> None:
        example = _result_example(_tool_section("get_operation_status"))
        assert example["content_trust"] == "untrusted_evidence"
        (element,) = example["operations"]
        assert element["message"] is None
        assert "content_trust" not in element


class TestOperationStatusProvenanceTableIsExhaustive:
    """TRUST-016: every field of the result and of an ``operations[]`` element is classified; message, dump_failures and tool_error are the evidence-derived ones."""

    def test_every_example_field_is_classified(self) -> None:
        example = _result_example(_tool_section("get_operation_status"))
        (element,) = example["operations"]
        assert set(example) | set(element) == set(_operation_status_fields())

    def test_the_models_have_exactly_the_classified_fields(self) -> None:
        from atoami.mcp.operation_status import OperationStatus, OperationStatusResult  # noqa: PLC0415

        assert set(OperationStatusResult.model_fields) | set(OperationStatus.model_fields) == set(_operation_status_fields())

    def test_message_dump_failures_and_tool_error_are_the_evidence_derived_fields(self) -> None:
        declared = _operation_status_fields()
        evidence_derived = {name for name, mark in declared.items() if mark == EVIDENCE_DERIVED_MARK}
        assert evidence_derived == {"message", "dump_failures", "tool_error"}


class TestContractMatrixAgreesWithTrustTable:
    """CTM-011: the two authoritative tables name the same content_trust set."""

    def test_matrix_applies_exactly_the_required_tools(self) -> None:
        trust = _trust_marks()
        matrix = _matrix_marks()
        required = {tool for tool, mark in trust.items() if mark == REQUIRED_MARK}
        applied = {tool for tool, mark in matrix.items() if mark == MATRIX_APPLIED_MARK}
        assert applied == required

    def test_every_trust_table_tool_is_in_the_matrix(self) -> None:
        trust = _trust_marks()
        assert set(trust) <= set(_matrix_marks())
        assert set(trust.values()) <= {REQUIRED_MARK, NOT_APPLIED_MARK}
