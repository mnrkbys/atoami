# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``record_investigation``: validate one batch of operations and append it to the investigation record as one update.

docs/mcp/07-tool-catalog.md「`record_investigation`」 is the contract; docs/design/03-data-model.md 3.8節 the data model.
A call is all or nothing: the shape of every operation is checked before the file is opened, the state-dependent rules
(an id that must exist, a version that must be the latest, a host the case registers) inside one write transaction, and any
failure rolls the transaction back. The order inside a transaction is the contract's: an ``update_id`` already recorded
answers first (with the stored result, whatever else has changed since), then ``base``, then the operations.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

from atoami.core.adhoc_jobs import SEARCH_OPERATION, read_job, result_jsonl_path
from atoami.core.failure import is_disk_full
from atoami.mcp.adhoc_catalog import ANALYSIS
from atoami.mcp.catalog import case_creation_operation_id, load_catalog
from atoami.mcp.envelopes import ObjectEnvelope
from atoami.mcp.errors import ToolFailure
from atoami.mcp.investigation_locator import check_arguments, row_target, validate_locator
from atoami.mcp.investigation_pins import pin_for
from atoami.mcp.investigation_store import (
    MAX_CALL_BYTES,
    MAX_OPS,
    MAX_REPORT_BYTES,
    MAX_REPORT_ROWS,
    MAX_SECTION_BYTES,
    dump,
    entity_row,
    investigation_exists,
    latest_report,
    latest_update_no,
    open_for_write,
    require_same_generation,
    unavailable,
    utc_now,
    version_row,
)
from atoami.mcp.operation_status import job_state_and_error, read_accepted_operation
from atoami.mcp.paging import canonical_json
from atoami.mcp.query_profile import OMISSIBLE_KEY_COLUMNS, key_columns
from atoami.mcp.read_scope import fingerprint
from atoami.mcp.row_ref import decode_row_ref
from atoami.mcp.row_value import RefChanged, RefRowMissing, read_row, read_row_value
from atoami.version import get_version

if TYPE_CHECKING:
    from collections.abc import Sequence

    from atoami.mcp.context import McpContext
    from atoami.mcp.row_ref import RowRef

UPDATE_KINDS = ("checkpoint", "draft", "followup", "correction", "consolidation")
CONFIDENCES = ("observed", "supported", "hypothesis")
COVERAGE_STATES = ("pending", "partial", "hit", "no_hit", "unavailable")
VIEWPOINTS = ("logon", "execution", "persistence", "injection", "file_activity", "network", "credentials", "anti_forensics")
CHANGE_KINDS = ("new", "strengthen", "correct", "weaken", "withdraw", "hold", "resolve", "unchanged")
ROLES = ("assert", "note")

_TEXT_LIMIT = 500
_ID_LIMIT = 128
_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:@+-]{1,128}$")
_UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{9}Z$")
_ARGUMENTS_LIMIT = 16 * 1024
_SEARCH_LIMIT = 4 * 1024
_ANSWER_LIMIT = MAX_SECTION_BYTES

#: What each operation takes (required, optional); a name outside both is refused with the valid ones.
OP_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "open_investigation": (("title",), ()),
    "add_observation": (("id", "host_id", "time_meaning", "fact", "tool", "arguments", "artifact_id", "locator"), ("utc", "reason")),
    "revise_observation": (("id", "reason", "host_id", "time_meaning", "fact", "tool", "arguments", "artifact_id", "locator"), ("utc", "change")),
    "withdraw_observation": (("id", "reason"), ("change",)),
    "add_finding": (("id", "statement", "confidence"), ("question", "target", "period", "alternative", "observation_ids", "hosts", "change")),
    "revise_finding": (("id", "statement", "confidence", "change"), ("question", "target", "period", "alternative", "observation_ids", "hosts")),
    "keep_finding": (("id", "version"), ("change",)),
    "withdraw_finding": (("id", "reason", "observation_ids"), ("change",)),
    "add_candidate": (("id",), ("observation_ids", "counterpart", "reason", "next_check", "hosts", "change")),
    "revise_candidate": (("id", "change"), ("observation_ids", "counterpart", "reason", "next_check", "hosts")),
    "resolve_candidate": (("id", "resolved_by"), ("change",)),
    "set_coverage": (("host_id", "viewpoint", "state", "scope"), ("result", "next_check", "reason", "add_searches", "change")),
    "record_question": (("question_id", "question", "answer"), ("report_no",)),
    "stage_section": (("staging_id", "section_id", "position", "heading", "text"), ("finding_refs", "candidate_refs", "observation_ids", "rows")),
    "publish_report": ((), ("label", "sections", "staging_id", "expected_sections")),
    "discard_staging": (("staging_id",), ()),
}


def invalid(*, message: str, **details: Any) -> ToolFailure:  # noqa: ANN401 -- details are whatever lets the caller correct the call
    return ToolFailure(error_code="E_RECORD_INVALID", message=message, details=details)


def limit_exceeded(*, name: str, maximum: int, message: str) -> ToolFailure:
    return ToolFailure(error_code="E_RECORD_LIMIT", message=message, details={"limit": name, "max": maximum})


class RecordResult(ObjectEnvelope):
    investigation_id: str
    update_no: int
    applied: dict[str, int]
    new_versions: list[dict[str, Any]]
    report_no: int | None = None
    replayed: bool


# --- the shape of one operation ----------------------------------------------------------------------------


class _Fields:
    """Typed access to one operation's fields; every failure names the operation (by position) and the field."""

    def __init__(self, index: int, raw: dict[str, Any], where: str = "", scope: str | None = None) -> None:
        self.index = index
        self.raw = raw
        self.where = where
        self.scope = scope if scope is not None else f"ops[{index}]"

    def fail(self, *, field: str, message: str) -> ToolFailure:
        field_name = f"{self.where}{field}"
        return invalid(message=f"{self.scope}.{field_name}: {message}", op=self.index, field=field_name)

    def has(self, name: str) -> bool:
        return name in self.raw and self.raw[name] is not None

    def text(self, name: str, *, limit: int = _TEXT_LIMIT, required: bool = True, empty: bool = False) -> str | None:
        if not self.has(name):
            if required:
                raise self.fail(field=name, message="is required")
            return None
        value = self.raw[name]
        if not isinstance(value, str):
            raise self.fail(field=name, message="must be a string")
        if not empty and not value.strip():
            raise self.fail(field=name, message="must not be empty")
        if len(value) > limit:
            raise limit_exceeded(
                name=name,
                maximum=limit,
                message=f"{self.scope}.{self.where}{name} is {len(value)} characters; the limit is {limit}, and nothing was written",
            )
        return value

    def ident(self, name: str, *, required: bool = True) -> str | None:
        value = self.text(name, limit=10_000, required=required)
        if value is not None and not _ID_PATTERN.match(value):
            raise self.fail(field=name, message=f"must be 1 to {_ID_LIMIT} characters of letters, digits and _ . : @ + -")
        return value

    def ids(self, name: str, *, minimum: int = 0, required: bool = False) -> list[str]:
        if not self.has(name):
            if required or minimum:
                raise self.fail(field=name, message=f"needs at least {max(minimum, 1)} id")
            return []
        value = self.raw[name]
        if not isinstance(value, list) or not all(isinstance(item, str) and _ID_PATTERN.match(item) for item in value):
            raise self.fail(field=name, message="must be a list of ids")
        if len(value) < minimum:
            raise self.fail(field=name, message=f"needs at least {minimum} id")
        return list(dict.fromkeys(value))

    def enum(self, name: str, values: tuple[str, ...], *, required: bool = True) -> str | None:
        if not self.has(name):
            if required:
                raise self.fail(field=name, message="is required")
            return None
        value = self.raw[name]
        if value not in values:
            raise self.fail(field=name, message=f"must be one of {list(values)}")
        return str(value)

    def integer(self, name: str, *, minimum: int = 1, required: bool = True) -> int | None:
        if not self.has(name):
            if required:
                raise self.fail(field=name, message="is required")
            return None
        value = self.raw[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise self.fail(field=name, message=f"must be an integer of at least {minimum}")
        return value

    def mapping(self, name: str, *, limit: int, required: bool = True) -> dict[str, Any] | None:
        if not self.has(name):
            if required:
                raise self.fail(field=name, message="is required")
            return None
        value = self.raw[name]
        if not isinstance(value, dict):
            raise self.fail(field=name, message="must be an object")
        if len(canonical_json(value)) > limit:
            raise limit_exceeded(name=name, maximum=limit, message=f"{self.scope}.{self.where}{name} is over {limit} bytes; nothing was written")
        return value

    def utc(self) -> str | None:
        if not self.has("utc"):
            return None
        value = self.raw["utc"]
        if not isinstance(value, str) or not _UTC_PATTERN.match(value):
            raise self.fail(field="utc", message="must be YYYY-MM-DDTHH:MM:SS.fffffffffZ or null")
        return value


@dataclass(slots=True)
class Change:
    kind: str | None = None
    reason: str | None = None
    evidence_ids: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    question_id: str | None = None


@dataclass(slots=True)
class Op:
    index: int
    name: str
    data: dict[str, Any]
    change: Change = field(default_factory=Change)


def _place(locator: dict[str, Any]) -> dict[str, Any]:
    """What makes two locators the same place. A row's ``_ref`` names it, so how its ``where`` is written does not (ADR-0262)."""
    return {name: value for name, value in locator.items() if not (locator["kind"] == "row" and name == "where")}


def _parse_change(fields: _Fields) -> Change:
    if not fields.has("change"):
        return Change()
    raw = fields.raw["change"]
    if not isinstance(raw, dict):
        raise fields.fail(field="change", message="must be an object")
    unknown = sorted(set(raw) - {"kind", "reason", "evidence_ids", "sections", "question_id"})
    if unknown:
        raise fields.fail(field="change", message=f"does not take {unknown}; valid: kind, reason, evidence_ids, sections, question_id")
    inner = _Fields(fields.index, raw, where="change.")
    return Change(
        kind=inner.enum("kind", CHANGE_KINDS, required=False),
        reason=inner.text("reason", required=False),
        evidence_ids=inner.ids("evidence_ids"),
        sections=inner.ids("sections"),
        question_id=inner.ident("question_id", required=False),
    )


def _parse_refs(fields: _Fields, name: str) -> list[dict[str, Any]]:
    if not fields.has(name):
        return []
    raw = fields.raw[name]
    if not isinstance(raw, list):
        raise fields.fail(field=name, message="must be a list")
    refs = []
    for position, item in enumerate(raw):
        inner = _Fields(fields.index, item if isinstance(item, dict) else {}, where=f"{name}[{position}].")
        if not isinstance(item, dict):
            raise fields.fail(field=f"{name}[{position}]", message="must be an object with id, version and role")
        refs.append({"id": inner.ident("id"), "version": inner.integer("version"), "role": inner.enum("role", ROLES)})
    return refs


#: How many row errors ``details`` describes, how many of them the message repeats, and how long one reason may be.
_MAX_ROW_ERRORS = 50
_MAX_ROW_ERRORS_IN_MESSAGE = 5
_MAX_ROW_REASON = 500


def _row_error(section_id: str | None, mark: str | None, row: int | None, code: str, reason: str) -> dict[str, Any]:
    """One row of a section that cannot be named; ``row`` is its position in ``rows``."""
    if len(reason) > _MAX_ROW_REASON:
        reason = reason[: _MAX_ROW_REASON - 3] + "..."
    return {"section_id": section_id, "mark": mark, "row": row, "code": code, "reason": reason}


def rows_refused(errors: list[dict[str, Any]], *, saved: bool = True) -> ToolFailure:
    """One failure for every row error of a call: all the marks, and the reasons of the first ones."""
    marks: dict[str, list[str]] = {}
    for error in errors:
        if error["mark"] is not None:
            named = marks.setdefault(str(error["section_id"]), [])
            if error["mark"] not in named:
                named.append(error["mark"])
    listed = errors[:_MAX_ROW_ERRORS_IN_MESSAGE]
    text = "; ".join(
        f"section {error['section_id']!r}, "
        + (f"row mark {error['mark']!r}" if error["mark"] is not None else "rows" if error["row"] is None else f"rows[{error['row']}]")
        + f": {error['reason']}"
        for error in listed
    )
    if len(errors) > len(listed):
        text += f"; and {len(errors) - len(listed)} more (details.row_errors, details.failed_marks)"
    remedy = "correct the rows, or remove them and their [row:<mark>] in the text, then send again"
    return invalid(
        message=f"{len(errors)} row error(s){'; nothing was written' if saved else ''}; {remedy}: {text}",
        field="rows",
        row_errors=errors[:_MAX_ROW_ERRORS],
        row_errors_total=len(errors),
        row_errors_omitted=max(0, len(errors) - _MAX_ROW_ERRORS),
        failed_marks=marks,
    )


def _row_target_problem(ref_text: str, where: dict[str, Any]) -> str | None:
    """What is wrong with ``ref`` and ``where`` themselves, told without reading a store."""
    try:
        row_target(ref_text, where)
    except ToolFailure as failure:
        return failure.error_object.message.replace("locator.", "")
    return None


def _parse_rows(fields: _Fields, section_id: str | None) -> tuple[list[dict[str, Any]], list[int], list[dict[str, Any]]]:
    """The rows a section names, each with the mark its text uses (ADR-0318), their positions in ``rows``, and what is wrong with the others."""
    if not fields.has("rows"):
        return [], [], []
    value = fields.raw["rows"]
    if not isinstance(value, list):
        return [], [], [_row_error(section_id, None, None, "shape", "rows must be a list")]
    named: list[dict[str, Any]] = []
    positions: list[int] = []
    errors: list[dict[str, Any]] = []
    marks: dict[str, list[int]] = {}
    for position, item in enumerate(value):
        mark = item.get("mark") if isinstance(item, dict) else None
        if not isinstance(mark, str) or not _ID_PATTERN.match(mark):
            mark = None
        else:
            marks.setdefault(mark, []).append(position)
        if not isinstance(item, dict) or set(item) != {"mark", "ref", "where"}:
            errors.append(_row_error(section_id, mark, position, "shape", "must be an object with mark, ref and where"))
            continue
        inner = _Fields(fields.index, item, f"{fields.where}rows[{position}].", fields.scope)
        try:
            named.append({"mark": inner.ident("mark"), "ref": inner.text("ref", limit=2048), "where": inner.mapping("where", limit=4096)})
            positions.append(position)
        except ToolFailure as failure:
            if failure.error_object.error_code != "E_RECORD_INVALID":
                raise
            errors.append(_row_error(section_id, mark, position, "shape", failure.error_object.message))
    errors.extend(
        _row_error(section_id, mark, found[0], "repeated_mark", "the section gives this mark more than once")
        for mark, found in sorted(marks.items())
        if len(found) > 1
    )
    return named, positions, errors


def parse_section(fields: _Fields) -> dict[str, Any]:
    """One report section as it is stored: text, position and its citations. ``fields`` points at the section's own keys."""
    heading = fields.text("heading", limit=200)
    text = fields.text("text", limit=10_000_000, empty=True)
    assert text is not None  # noqa: S101 -- required
    if len(text.encode("utf-8", "surrogatepass")) > MAX_SECTION_BYTES:
        raise limit_exceeded(
            name="section_bytes",
            maximum=MAX_SECTION_BYTES,
            message=f"ops[{fields.index}] section {fields.raw.get('section_id')!r} is over {MAX_SECTION_BYTES} bytes; nothing was written",
        )
    section_id = fields.ident("section_id")
    rows, row_positions, row_errors = _parse_rows(fields, section_id)
    return {
        "section_id": section_id,
        "position": fields.integer("position"),
        "heading": heading,
        "text": text,
        "finding_refs": _parse_refs(fields, "finding_refs"),
        "candidate_refs": _parse_refs(fields, "candidate_refs"),
        "observation_ids": fields.ids("observation_ids"),
        "rows": rows,
        "row_positions": row_positions,
        "row_errors": row_errors,
    }


_DRAFT_SECTION_KEYS = ("section_id", "position", "heading", "text", "finding_refs", "candidate_refs", "observation_ids", "rows")


def parse_draft_sections(raw: Any) -> list[dict[str, Any]]:  # noqa: ANN401 -- the caller's JSON
    """The sections of a report not yet saved, as ``check`` takes them: the shape ``publish_report`` takes, with ``text`` optional."""
    if not isinstance(raw, list):
        raise invalid(message="sections must be a list of sections", field="sections")
    sections = []
    errors: list[dict[str, Any]] = []
    for position, item in enumerate(raw):
        if not isinstance(item, dict):
            raise invalid(message=f"sections[{position}] must be an object", field="sections")
        unknown = sorted(set(item) - set(_DRAFT_SECTION_KEYS))
        if unknown:
            raise invalid(
                message=f"sections[{position}] does not take {unknown}; valid: {list(_DRAFT_SECTION_KEYS)}",
                field="sections",
                valid_fields=list(_DRAFT_SECTION_KEYS),
            )
        fields = _Fields(position, item, scope=f"sections[{position}]")
        section_id = fields.ident("section_id")
        rows, row_positions, row_errors = _parse_rows(fields, section_id)
        errors.extend(row_errors)
        for position_in_rows, named in zip(row_positions, rows, strict=True):
            problem = _row_target_problem(named["ref"], named["where"])
            if problem is not None:
                errors.append(_row_error(section_id, named["mark"], position_in_rows, "shape", problem))
        sections.append(
            {
                "section_id": section_id,
                "text": fields.text("text", limit=10_000_000, required=False, empty=True),
                "finding_refs": _parse_refs(fields, "finding_refs"),
                "candidate_refs": _parse_refs(fields, "candidate_refs"),
                "observation_ids": fields.ids("observation_ids"),
                "rows": rows,
            }
        )
    if errors:
        raise rows_refused(errors, saved=False)
    ids = [section["section_id"] for section in sections]
    if len(set(ids)) != len(ids):
        raise invalid(message="sections repeats a section_id", field="sections", section_ids=ids)
    return sections


def _parse_op(index: int, raw: Any) -> Op:  # noqa: ANN401, C901, PLR0912, PLR0915 -- one branch per operation kind, on a raw JSON value
    if not isinstance(raw, dict) or not isinstance(raw.get("op"), str):
        raise invalid(message=f"ops[{index}] must be an object with an op", op=index, field="op", valid_ops=list(OP_FIELDS))
    name = raw["op"]
    if name not in OP_FIELDS:
        raise invalid(
            message=f"ops[{index}].op {name!r} is not an operation; valid: {list(OP_FIELDS)}", op=index, field="op", valid_ops=list(OP_FIELDS)
        )
    required, optional = OP_FIELDS[name]
    unknown = sorted(set(raw) - {"op", *required, *optional})
    if unknown:
        raise invalid(
            message=f"ops[{index}] ({name}) does not take {unknown}; valid: {[*required, *optional]}",
            op=index,
            field=unknown[0],
            valid_fields=[*required, *optional],
        )
    fields = _Fields(index, raw)
    data: dict[str, Any] = {}
    change = _parse_change(fields) if "change" in (*required, *optional) else Change()

    def observation_body() -> dict[str, Any]:
        arguments = fields.mapping("arguments", limit=_ARGUMENTS_LIMIT)
        host_id, artifact_id, tool = fields.ident("host_id"), fields.ident("artifact_id"), fields.text("tool", limit=_ID_LIMIT)
        assert host_id is not None  # noqa: S101 -- required
        assert artifact_id is not None  # noqa: S101 -- required
        assert tool is not None  # noqa: S101 -- required
        try:
            locator = validate_locator(tool, raw.get("locator"), host_id=host_id, artifact_id=artifact_id)
        except ToolFailure as failure:
            raise ToolFailure(
                error_code=failure.error_object.error_code,
                message=f"ops[{index}]: {failure.error_object.message}",
                details={**(failure.error_object.details or {}), "op": index},
            ) from failure
        return {
            "host_id": host_id,
            "utc": fields.utc(),
            "time_meaning": fields.text("time_meaning"),
            "fact": fields.text("fact"),
            "tool": tool,
            "arguments": arguments,
            "artifact_id": artifact_id,
            "locator": locator,
            "transcribed": True,
        }

    def finding_body() -> dict[str, Any]:
        return {
            "question": fields.text("question", required=False),
            "target": fields.text("target", required=False),
            "period": fields.text("period", required=False),
            "statement": fields.text("statement"),
            "confidence": fields.enum("confidence", CONFIDENCES),
            "alternative": fields.text("alternative", required=False),
            "observation_ids": fields.ids("observation_ids"),
            "hosts": fields.ids("hosts"),
        }

    if name == "open_investigation":
        data = {"title": fields.text("title", limit=200)}
    elif name in {"add_observation", "revise_observation"}:
        data = {"id": fields.ident("id"), "body": observation_body()}
        data["reason"] = fields.text("reason", required=name == "revise_observation")
    elif name == "withdraw_observation":
        data = {"id": fields.ident("id"), "reason": fields.text("reason")}
    elif name in {"add_finding", "revise_finding"}:
        data = {"id": fields.ident("id"), "body": finding_body()}
    elif name == "keep_finding":
        data = {"id": fields.ident("id"), "version": fields.integer("version")}
    elif name == "withdraw_finding":
        data = {"id": fields.ident("id"), "reason": fields.text("reason"), "observation_ids": fields.ids("observation_ids", minimum=1, required=True)}
    elif name in {"add_candidate", "revise_candidate"}:
        data = {
            "id": fields.ident("id"),
            "body": {
                "observation_ids": fields.ids("observation_ids"),
                "counterpart": fields.text("counterpart", required=False),
                "reason": fields.text("reason", required=False),
                "next_check": fields.text("next_check", required=False),
                "hosts": fields.ids("hosts"),
            },
        }
        if name == "revise_candidate":
            data["present"] = sorted(key for key in ("observation_ids", "counterpart", "reason", "next_check", "hosts") if key in raw)
    elif name == "resolve_candidate":
        resolved = raw.get("resolved_by")
        if not isinstance(resolved, dict) or len(resolved) != 1 or next(iter(resolved)) not in {"finding_id", "dismissed", "held_as"}:
            raise fields.fail(field="resolved_by", message="must be one of {finding_id}, {dismissed: reason} or {held_as: reason}")
        key = next(iter(resolved))
        inner = _Fields(index, resolved, where="resolved_by.")
        value = inner.ident("finding_id") if key == "finding_id" else inner.text(key)
        data = {"id": fields.ident("id"), "resolved_by": {key: value}}
    elif name == "set_coverage":
        searches = raw.get("add_searches", [])
        if not isinstance(searches, list) or not all(isinstance(item, dict) and len(canonical_json(item)) <= _SEARCH_LIMIT for item in searches):
            raise fields.fail(field="add_searches", message=f"must be a list of objects of at most {_SEARCH_LIMIT} bytes each")
        data = {
            "host_id": fields.ident("host_id"),
            "viewpoint": fields.enum("viewpoint", VIEWPOINTS),
            "state": fields.enum("state", COVERAGE_STATES),
            "scope": fields.text("scope"),
            "result": fields.text("result", required=False),
            "next_check": fields.text("next_check", required=False),
            "reason": fields.text("reason", required=False),
            "add_searches": searches,
        }
    elif name == "record_question":
        answer = fields.text("answer", limit=10_000_000, empty=True)
        assert answer is not None  # noqa: S101 -- required
        if len(answer.encode("utf-8", "surrogatepass")) > _ANSWER_LIMIT:
            raise limit_exceeded(
                name="answer_bytes", maximum=_ANSWER_LIMIT, message=f"ops[{index}].answer is over {_ANSWER_LIMIT} bytes; nothing was written"
            )
        data = {
            "question_id": fields.ident("question_id"),
            "question": fields.text("question", limit=4096),
            "answer": answer,
            "report_no": fields.integer("report_no", required=False),
        }
    elif name == "stage_section":
        data = {"staging_id": fields.ident("staging_id"), **parse_section(fields)}
    elif name == "publish_report":
        has_inline, has_staging = fields.has("sections"), fields.has("staging_id")
        if has_inline == has_staging:
            raise fields.fail(field="sections", message="give either sections or staging_id with expected_sections")
        data = {"label": fields.text("label", limit=_ID_LIMIT, required=False)}
        if has_inline:
            if not isinstance(raw["sections"], list) or not raw["sections"]:
                raise fields.fail(field="sections", message="must be a non-empty list of sections")
            if fields.has("expected_sections"):
                raise fields.fail(field="expected_sections", message="belongs to a staged report")
            sections = []
            for position, item in enumerate(raw["sections"]):
                if not isinstance(item, dict):
                    raise fields.fail(field=f"sections[{position}]", message="must be an object")
                sections.append(parse_section(_Fields(index, item, where=f"sections[{position}].")))
            data["sections"] = sections
        else:
            data["staging_id"] = fields.ident("staging_id")
            expected = fields.ids("expected_sections", minimum=1, required=True)
            if len(expected) != len(raw["expected_sections"]):
                raise fields.fail(field="expected_sections", message="must not repeat a section id")
            data["expected_sections"] = expected
    elif name == "discard_staging":
        data = {"staging_id": fields.ident("staging_id")}
    return Op(index, name, data, change)


# --- applying a call ------------------------------------------------------------------------------------------


class _Writer:
    """The state-dependent half: runs inside the write transaction and appends the rows of one update."""

    def __init__(self, conn: sqlite3.Connection, context: McpContext, case_id: str, investigation_id: str, update_no: int) -> None:
        self.conn = conn
        self.context = context
        self.case_id = case_id
        self.inv = investigation_id
        self.update_no = update_no
        self.applied: dict[str, int] = {}
        self.new_versions: list[dict[str, Any]] = []
        self.report_no: int | None = None
        self.update_questions: list[str] = []
        self.row_errors: list[dict[str, Any]] = []
        #: For each (staging_id, section_id) this call staged: the positions of its rows as sent, and the errors reported for them.
        self.staged_now: dict[tuple[str, str], tuple[list[int], list[dict[str, Any]]]] = {}
        self._hosts: set[str] | None = None

    # -- helpers

    def hosts(self) -> set[str]:
        if self._hosts is None:
            self._hosts = {host.host_id for host in load_catalog(self.context.cases_dir, self.case_id).hosts}
        return self._hosts

    def require_host(self, op: Op, host_id: str, name: str = "host_id") -> None:
        if host_id not in self.hosts():
            raise invalid(
                message=f"ops[{op.index}].{name}: host {host_id!r} is not registered in case {self.case_id!r}; call list_hosts",
                op=op.index,
                field=name,
                valid_hosts=sorted(self.hosts()),
            )

    def entity(self, kind: str, entity_id: str) -> sqlite3.Row | None:
        return entity_row(self.conn, self.inv, kind, entity_id, self.update_no)

    def require_entity(self, op: Op, kind: str, entity_id: str, name: str = "id") -> sqlite3.Row:
        row = self.entity(kind, entity_id)
        if row is None:
            raise invalid(
                message=f"ops[{op.index}].{name}: no {kind} {entity_id!r} in this investigation",
                op=op.index,
                field=name,
                entity_kind=kind,
                id=entity_id,
            )
        return row

    def require_live(self, op: Op, kind: str, entity_id: str) -> sqlite3.Row:
        row = self.require_entity(op, kind, entity_id)
        if row["withdrawn"]:
            raise invalid(message=f"ops[{op.index}].id: {kind} {entity_id!r} is withdrawn", op=op.index, field="id", entity_kind=kind, id=entity_id)
        return row

    def require_observations(self, op: Op, ids: list[str], name: str) -> None:
        for observation_id in ids:
            if self.entity("observation", observation_id) is None:
                raise invalid(message=f"ops[{op.index}].{name}: no observation {observation_id!r}", op=op.index, field=name, id=observation_id)

    def question_for(self, op: Op) -> str | None:
        explicit = op.change.question_id
        if explicit is not None:
            if (
                explicit not in self.update_questions
                and self.conn.execute("SELECT 1 FROM question WHERE investigation_id=? AND question_id=?", (self.inv, explicit)).fetchone() is None
            ):
                raise invalid(message=f"ops[{op.index}].change.question_id: no question {explicit!r}", op=op.index, field="change.question_id")
            return explicit
        if len(self.update_questions) == 1:
            return self.update_questions[0]
        if len(self.update_questions) > 1:
            raise invalid(
                message=f"ops[{op.index}]: this update records {len(self.update_questions)} questions, so the change must name its question_id",
                op=op.index,
                field="change.question_id",
                question_ids=list(self.update_questions),
            )
        return None

    def append_version(  # noqa: PLR0913 -- one version is fully described by these
        self,
        op: Op,
        kind: str,
        entity_id: str,
        body: dict[str, Any],
        *,
        withdrawn: bool = False,
        reason: str | None = None,
        change_kind: str,
        evidence: list[str] | None = None,
    ) -> int:
        previous = self.entity(kind, entity_id)
        version = (previous["version"] + 1) if previous is not None else 1
        reason = reason or op.change.reason
        self.conn.execute(
            "INSERT INTO entity_version (investigation_id, kind, entity_id, version, update_no, body, withdrawn, reason) VALUES (?,?,?,?,?,?,?,?)",
            (self.inv, kind, entity_id, version, self.update_no, dump(body), int(withdrawn), reason),
        )
        self.record_change(
            op, kind, entity_id, previous["version"] if previous is not None else None, version, change_kind, reason or op.change.reason, evidence
        )
        self.new_versions.append({"kind": kind, "id": entity_id, "version": version})
        return version

    def record_change(  # noqa: PLR0913, PLR0917 -- one change is fully described by these
        self,
        op: Op,
        kind: str,
        entity_id: str,
        from_version: int | None,
        to_version: int,
        change_kind: str,
        reason: str | None,
        evidence: list[str] | None,
    ) -> None:
        evidence_ids = evidence if evidence is not None else op.change.evidence_ids
        self.require_observations(op, evidence_ids, "change.evidence_ids")
        self.conn.execute(
            "INSERT INTO change (investigation_id, update_no, question_id, entity_kind, entity_id, from_version, to_version, change_kind, reason, evidence_ids, sections)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.inv,
                self.update_no,
                self.question_for(op),
                kind,
                entity_id,
                from_version,
                to_version,
                change_kind,
                reason,
                dump(evidence_ids),
                dump(op.change.sections),
            ),
        )

    def change_kind(self, op: Op, allowed: tuple[str, ...], default: str | None) -> str:
        kind = op.change.kind or default
        if kind is None or kind not in allowed:
            raise invalid(
                message=f"ops[{op.index}].change.kind must be one of {list(allowed)}", op=op.index, field="change.kind", valid_kinds=list(allowed)
            )
        if kind in {"correct", "weaken"} and (not op.change.reason or not op.change.evidence_ids):
            raise invalid(
                message=f"ops[{op.index}].change: a {kind} needs a reason and the observations that support it", op=op.index, field="change"
            )
        return kind

    # -- operations

    def apply(self, op: Op) -> None:
        self.applied[op.name] = self.applied.get(op.name, 0) + 1
        handler = getattr(self, f"_op_{op.name}")
        handler(op)

    def _op_open_investigation(self, op: Op) -> None:
        self.conn.execute(
            "INSERT INTO investigation (investigation_id, title, created_update_no) VALUES (?,?,?)", (self.inv, op.data["title"], self.update_no)
        )

    def _observation_key_taken(self, body: dict[str, Any], own_id: str | None) -> str | None:
        for row in self.conn.execute(
            """
            SELECT e.entity_id, e.body, e.withdrawn FROM entity_version e
            JOIN (SELECT entity_id, MAX(version) AS v FROM entity_version WHERE investigation_id=? AND kind='observation' GROUP BY entity_id) m
              ON e.entity_id = m.entity_id AND e.version = m.v
            WHERE e.investigation_id=? AND e.kind='observation'
            """,
            (self.inv, self.inv),
        ):
            if row["withdrawn"] or row["entity_id"] == own_id:
                continue
            other = json.loads(row["body"])
            same = all(other[key] == body[key] for key in ("host_id", "artifact_id", "tool", "arguments", "time_meaning"))
            if same and _place(other["locator"]) == _place(body["locator"]):
                return str(row["entity_id"])
        return None

    def _check_citation(self, op: Op, body: dict[str, Any]) -> None:
        """What a locator's shape alone cannot say: a row's key is the key of the row its ``_ref`` names; any other citation stores a call its tool accepts."""
        locator = body["locator"]
        if locator["kind"] == "row":
            self._check_row_citation(op, locator)
            return
        try:
            check_arguments(self.context, body["tool"], locator, body["arguments"], case_id=self.case_id)
            pinned = pin_for(self.context, self.case_id, body["tool"], locator, body["arguments"])
            if pinned is not None:
                body["pinned"] = pinned  # what a read compares with, without running the call
        except ToolFailure as failure:
            raise ToolFailure(
                error_code=failure.error_object.error_code,
                message=f"ops[{op.index}].arguments: {failure.error_object.message}",
                details={**(failure.error_object.details or {}), "op": op.index},
            ) from failure
        if locator["kind"] == "adhoc_row":
            self._check_adhoc_row_citation(op, locator, body["arguments"]["operation_id"])

    def _check_adhoc_row_citation(self, op: Op, locator: dict[str, Any], operation_id: str) -> None:
        """The row is one a completed job of this case stored; the count is the one the job recorded, so no result is read."""
        case_dir = self.context.cases_dir / self.case_id
        named = f"ops[{op.index}].arguments.operation_id {operation_id!r}"
        again = "cite the operation_id of a completed job (list_adhoc_jobs shows them) and the _row of a row get_adhoc_result returned"

        def refuse(problem: str, field: str = "arguments") -> NoReturn:
            raise invalid(message=f"{problem}; {again}", op=op.index, field=field)

        # Acceptance first: an id that names no job of this case must not reach the job directory.
        kind = read_accepted_operation(case_dir, operation_id)
        if kind not in (ANALYSIS, SEARCH_OPERATION):
            refuse(f"{named} is not a job of this case whose rows get_adhoc_result reads")
        derived = job_state_and_error(case_dir, operation_id)
        if derived is None or derived[0] != "completed":
            refuse(f"{named} is not completed (its state is {derived and derived[0]})")
        job = read_job(case_dir, operation_id)
        if job is None or not result_jsonl_path(case_dir, operation_id).is_file():
            refuse(f"{named}: its result has been deleted; run the job again if the row is needed")
        count = int(job.get("result_count", 0))
        if locator["row"] >= count:
            refuse(f"ops[{op.index}].locator.row {locator['row']} is outside the {count} rows of the job", "locator")

    def _check_row_citation(self, op: Op, locator: dict[str, Any]) -> None:
        ref = decode_row_ref(locator["ref"])
        where = f"ops[{op.index}].locator"
        if ref.case_id != self.case_id:
            raise invalid(message=f"{where}.ref names another case than {self.case_id!r}", op=op.index, field="locator")
        try:
            now = fingerprint(self.context, self.case_id, ref.capability, ref.host_id, ref.artifact_id).get(f"{ref.host_id}/{ref.artifact_id}")
        except ToolFailure as failure:
            raise invalid(
                message=f"{where}.ref: its store cannot be read now: {failure.error_object.message}", op=op.index, field="locator"
            ) from failure
        if now != ref.generation:
            raise invalid(
                message=f"{where}.ref was read from an earlier generation of its store; query the row again and cite the new _ref",
                op=op.index,
                field="locator",
            )
        for column, spec in locator["where"].items():
            operators = spec if isinstance(spec, dict) else {"in" if isinstance(spec, list) else "eq": spec}
            if set(operators) not in ({"eq"}, {"is_null"}):
                continue
            expected = operators.get("eq") if "eq" in operators else None
            actual = self._cited_value(op, ref, column)
            if actual != expected:
                raise invalid(
                    message=f"{where}.where says {column} is {expected!r}, but the row the ref names has {actual!r}; the key and the ref must name the same row",
                    op=op.index,
                    field="locator",
                )
        filled: dict[str, Any] = {}
        for column in key_columns(ref.capability):
            if column in OMISSIBLE_KEY_COLUMNS and column not in locator["where"]:
                value = self._cited_value(op, ref, column)
                filled[column] = {"is_null": True} if value is None else {"eq": value}
        locator["where"] = {**locator["where"], **filled}  # a new object: the caller's arguments stay as sent

    def _cited_value(self, op: Op, ref: RowRef, column: str) -> Any:  # noqa: ANN401 -- the stored value of a column
        """``column`` of the row a citation's ``_ref`` names, or ``E_RECORD_INVALID`` when that row cannot be read."""
        where = f"ops[{op.index}].locator"
        try:
            return read_row_value(self.context.cases_dir, ref, column)
        except (RefChanged, RefRowMissing) as failure:
            raise invalid(
                message=f"{where}.ref: the row it names is gone or its store changed while it was checked; query the row again",
                op=op.index,
                field="locator",
            ) from failure
        except ToolFailure as failure:
            raise invalid(
                message=f"{where}.ref: the row it names cannot be read: {failure.error_object.message}", op=op.index, field="locator"
            ) from failure

    def _op_add_observation(self, op: Op) -> None:
        if self.entity("observation", op.data["id"]) is not None:
            raise invalid(
                message=f"ops[{op.index}].id: observation {op.data['id']!r} already exists", op=op.index, field="id", existing_id=op.data["id"]
            )
        body = op.data["body"]
        self.require_host(op, body["host_id"])
        self._check_citation(op, body)
        existing = self._observation_key_taken(body, None)
        if existing is not None:
            raise invalid(
                message=f"ops[{op.index}]: the observation of that place and time meaning is already recorded as {existing!r}; use it",
                op=op.index,
                field="id",
                existing_id=existing,
            )
        self.append_version(op, "observation", op.data["id"], body, change_kind="new", reason=op.data.get("reason"))

    def _op_revise_observation(self, op: Op) -> None:
        self.require_live(op, "observation", op.data["id"])
        body = op.data["body"]
        self.require_host(op, body["host_id"])
        self._check_citation(op, body)
        existing = self._observation_key_taken(body, op.data["id"])
        if existing is not None:
            raise invalid(
                message=f"ops[{op.index}]: another observation, {existing!r}, already has that place and time meaning",
                op=op.index,
                field="id",
                existing_id=existing,
            )
        self.append_version(op, "observation", op.data["id"], body, change_kind="correct", reason=op.data["reason"])

    def _op_withdraw_observation(self, op: Op) -> None:
        row = self.require_live(op, "observation", op.data["id"])
        self.append_version(
            op, "observation", op.data["id"], json.loads(row["body"]), withdrawn=True, reason=op.data["reason"], change_kind="withdraw"
        )

    def _finding_body(self, op: Op) -> dict[str, Any]:
        body = dict(op.data["body"])
        self.require_observations(op, body["observation_ids"], "observation_ids")
        for host_id in body["hosts"]:
            self.require_host(op, host_id, "hosts")
        return body

    def _op_add_finding(self, op: Op) -> None:
        if self.entity("finding", op.data["id"]) is not None:
            raise invalid(message=f"ops[{op.index}].id: finding {op.data['id']!r} already exists; use revise_finding", op=op.index, field="id")
        self.append_version(op, "finding", op.data["id"], self._finding_body(op), change_kind=self.change_kind(op, ("new",), "new"))

    def _op_revise_finding(self, op: Op) -> None:
        self.require_live(op, "finding", op.data["id"])
        self.append_version(
            op, "finding", op.data["id"], self._finding_body(op), change_kind=self.change_kind(op, ("strengthen", "correct", "weaken"), None)
        )

    def _op_keep_finding(self, op: Op) -> None:
        if version_row(self.conn, self.inv, "finding", op.data["id"], op.data["version"]) is None or self.entity("finding", op.data["id"]) is None:
            raise invalid(message=f"ops[{op.index}]: finding {op.data['id']!r} has no version {op.data['version']}", op=op.index, field="version")
        self.record_change(op, "finding", op.data["id"], op.data["version"], op.data["version"], "unchanged", op.change.reason, [])

    def _op_withdraw_finding(self, op: Op) -> None:
        row = self.require_live(op, "finding", op.data["id"])
        self.require_observations(op, op.data["observation_ids"], "observation_ids")
        self.append_version(
            op,
            "finding",
            op.data["id"],
            json.loads(row["body"]),
            withdrawn=True,
            reason=op.data["reason"],
            change_kind="withdraw",
            evidence=op.data["observation_ids"],
        )

    def _candidate_body(self, op: Op, previous: dict[str, Any] | None) -> dict[str, Any]:
        body = {key: value for key, value in op.data["body"].items() if value not in (None, [])}
        if previous is not None:
            present = set(op.data.get("present", ()))
            body = {**{key: value for key, value in previous.items() if key not in present}, **body}
        self.require_observations(op, body.get("observation_ids", []), "observation_ids")
        for host_id in body.get("hosts", []):
            self.require_host(op, host_id, "hosts")
        return body

    def _op_add_candidate(self, op: Op) -> None:
        if self.entity("candidate", op.data["id"]) is not None:
            raise invalid(message=f"ops[{op.index}].id: candidate {op.data['id']!r} already exists; use revise_candidate", op=op.index, field="id")
        self.append_version(op, "candidate", op.data["id"], self._candidate_body(op, None), change_kind=self.change_kind(op, ("new", "hold"), "new"))

    def _op_revise_candidate(self, op: Op) -> None:
        row = self.require_live(op, "candidate", op.data["id"])
        previous = json.loads(row["body"])
        self.append_version(
            op,
            "candidate",
            op.data["id"],
            self._candidate_body(op, previous),
            change_kind=self.change_kind(op, ("strengthen", "correct", "weaken", "hold"), None),
        )

    def _op_resolve_candidate(self, op: Op) -> None:
        row = self.require_live(op, "candidate", op.data["id"])
        resolved = op.data["resolved_by"]
        if "finding_id" in resolved:
            self.require_live(op, "finding", resolved["finding_id"])
        body = {**json.loads(row["body"]), "resolved_by": resolved}
        self.append_version(op, "candidate", op.data["id"], body, change_kind="resolve")

    def _op_set_coverage(self, op: Op) -> None:
        data = op.data
        self.require_host(op, data["host_id"])
        entity_id = f"{data['host_id']}:{data['viewpoint']}"
        previous = self.entity("coverage", entity_id)
        searches = [*(json.loads(previous["body"]).get("searches", []) if previous is not None else []), *data["add_searches"]]
        body = {key: data[key] for key in ("host_id", "viewpoint", "state", "scope", "result", "next_check", "reason") if data.get(key) is not None}
        body["searches"] = searches
        default = "new" if previous is None else "strengthen"
        self.append_version(op, "coverage", entity_id, body, change_kind=self.change_kind(op, ("new", "strengthen", "correct", "weaken"), default))

    def _op_record_question(self, op: Op) -> None:
        data = op.data
        if (
            self.conn.execute("SELECT 1 FROM question WHERE investigation_id=? AND question_id=?", (self.inv, data["question_id"])).fetchone()
            is not None
        ):
            raise invalid(
                message=f"ops[{op.index}].question_id: question {data['question_id']!r} is already recorded", op=op.index, field="question_id"
            )
        report_no = data["report_no"]
        if report_no is None:
            latest = latest_report(self.conn, self.inv, self.update_no - 1)
            report_no = latest["report_no"] if latest is not None else None
        elif self.conn.execute("SELECT 1 FROM report WHERE investigation_id=? AND report_no=?", (self.inv, report_no)).fetchone() is None:
            raise invalid(message=f"ops[{op.index}].report_no: no report {report_no} in this investigation", op=op.index, field="report_no")
        self.conn.execute(
            "INSERT INTO question (investigation_id, question_id, update_no, question, answer, report_no) VALUES (?,?,?,?,?,?)",
            (self.inv, data["question_id"], self.update_no, data["question"], data["answer"], report_no),
        )

    def _check_named_rows(self, op: Op, section: dict[str, Any], *, reported: Sequence[dict[str, Any]] = ()) -> list[dict[str, Any]]:
        """Every named row is read now: the store is the generation of the ``_ref`` and the row holds what ``where`` says.

        Nothing is refused here: the errors of all rows of the call are kept for :meth:`refuse_rows`. ``reported`` are those the
        same rows already gave when this call staged them; returns those of the section.
        """
        errors = list(section.get("row_errors", ()))
        positions = section.get("row_positions", range(len(section["rows"])))
        for position, item in zip(positions, section["rows"], strict=True):
            problem = self._named_row_problem(item["ref"], item["where"])
            if problem is not None:
                errors.append(_row_error(section["section_id"], item["mark"], position, *problem))
        self.row_errors.extend({"op": op.index, **error} for error in errors if error not in reported)
        return errors

    def refuse_rows(self) -> None:
        if self.row_errors:
            raise rows_refused(self.row_errors)

    def _named_row_problem(self, ref_text: str, where: dict[str, Any]) -> tuple[str, str] | None:  # noqa: PLR0911 -- one return per reason
        """Why the row of a report cannot be named by ``ref_text`` and ``where`` (code and reason), or ``None``.

        The reason names columns, never a value: a row holds evidence, which may be long or a secret.
        """
        shape = _row_target_problem(ref_text, where)
        if shape is not None:
            return "shape", shape
        try:
            ref = row_target(ref_text, where)
            if ref.case_id != self.case_id:
                return "other_case", f"the ref names another case than {self.case_id!r}"
            row = read_row(self.context.cases_dir, ref)
        except RefChanged:
            return "ref_stale", "the ref was read from an earlier generation of its store, or the store is being written; query the row again"
        except RefRowMissing:
            return "row_missing", "the store holds no such row"
        except ToolFailure as failure:
            return "not_readable", failure.error_object.message.replace("locator.", "")
        absent = [column for column in where if column not in row]  # an older store without the column: nothing says it is null there
        if absent:
            return "column_missing", f"where names {', '.join(absent)}, which the store of the row does not hold"
        different = []
        for column, spec in where.items():
            operators = spec if isinstance(spec, dict) else {"in" if isinstance(spec, list) else "eq": spec}
            if row[column] != operators.get("eq"):
                different.append(column)
        if different:
            return "where_mismatch", f"the row the ref names has another value than where gives for {', '.join(different)}"
        return None

    def _op_stage_section(self, op: Op) -> None:
        data = op.data
        self.staged_now[data["staging_id"], data["section_id"]] = (data["row_positions"], self._check_named_rows(op, data))
        key = (self.inv, data["staging_id"], data["section_id"])
        self.conn.execute("DELETE FROM staging_rows WHERE investigation_id=? AND staging_id=? AND section_id=?", key)
        if data["rows"]:
            self.conn.execute("INSERT INTO staging_rows VALUES (?,?,?,?)", (*key, dump(data["rows"])))
        self.conn.execute(
            "INSERT OR REPLACE INTO staging (investigation_id, staging_id, section_id, position, heading, text, finding_refs, candidate_refs, observation_ids) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                self.inv,
                data["staging_id"],
                data["section_id"],
                data["position"],
                data["heading"],
                data["text"],
                dump(data["finding_refs"]),
                dump(data["candidate_refs"]),
                dump(data["observation_ids"]),
            ),
        )

    def _op_discard_staging(self, op: Op) -> None:
        self.conn.execute("DELETE FROM staging WHERE investigation_id=? AND staging_id=?", (self.inv, op.data["staging_id"]))
        self.conn.execute("DELETE FROM staging_rows WHERE investigation_id=? AND staging_id=?", (self.inv, op.data["staging_id"]))

    def _staged_sections(self, op: Op) -> list[dict[str, Any]]:
        staging_id, expected = op.data["staging_id"], op.data["expected_sections"]
        rows = self.conn.execute(
            "SELECT * FROM staging WHERE investigation_id=? AND staging_id=? ORDER BY position", (self.inv, staging_id)
        ).fetchall()
        staged = [row["section_id"] for row in rows]
        positions = [row["position"] for row in rows]
        if staged != expected or positions != list(range(1, len(rows) + 1)):
            raise invalid(
                message=f"ops[{op.index}]: the staged sections do not match expected_sections; nothing was published",
                op=op.index,
                field="expected_sections",
                missing=[item for item in expected if item not in staged],
                unexpected=[item for item in staged if item not in expected],
                staged=staged,
                positions=positions,
            )
        loads = json.loads
        named = {
            row["section_id"]: loads(row["named"])
            for row in self.conn.execute(
                "SELECT section_id, named FROM staging_rows WHERE investigation_id=? AND staging_id=?", (self.inv, staging_id)
            )
        }
        return [
            {
                "section_id": row["section_id"],
                "position": row["position"],
                "heading": row["heading"],
                "text": row["text"],
                "finding_refs": loads(row["finding_refs"]),
                "candidate_refs": loads(row["candidate_refs"]),
                "observation_ids": loads(row["observation_ids"]),
                "rows": named.get(row["section_id"], []),
            }
            for row in rows
        ]

    def _check_ref(self, op: Op, section_id: str, kind: str, ref: dict[str, Any]) -> None:
        latest = self.entity(kind, ref["id"])
        where = f"section {section_id!r} cites {kind} {ref['id']!r} version {ref['version']}"
        if latest is None or version_row(self.conn, self.inv, kind, ref["id"], ref["version"]) is None:
            raise invalid(
                message=f"ops[{op.index}]: {where}, which does not exist",
                op=op.index,
                field="finding_refs" if kind == "finding" else "candidate_refs",
                id=ref["id"],
                version=ref["version"],
            )
        replaced = ref["version"] < latest["version"]
        if ref["role"] == "assert" and (latest["withdrawn"] or replaced):
            raise invalid(
                message=f"ops[{op.index}]: {where} as a current judgment (assert), but it is {'withdrawn' if latest['withdrawn'] else 'replaced by version ' + str(latest['version'])}; cite the latest version, or use role note to explain the change",
                op=op.index,
                field="role",
                id=ref["id"],
                version=ref["version"],
                latest_version=latest["version"],
            )
        if ref["role"] == "note" and not (latest["withdrawn"] or replaced):
            raise invalid(
                message=f"ops[{op.index}]: {where} as a note, but it is neither withdrawn nor replaced; use role assert",
                op=op.index,
                field="role",
                id=ref["id"],
                version=ref["version"],
            )

    def _op_publish_report(self, op: Op) -> None:  # noqa: C901, PLR0912 -- one pass over the sections, with each check named
        sections = op.data["sections"] if "sections" in op.data else self._staged_sections(op)
        positions = sorted(section["position"] for section in sections)
        ids = [section["section_id"] for section in sections]
        if len(set(ids)) != len(ids) or positions != list(range(1, len(sections) + 1)):
            raise invalid(
                message=f"ops[{op.index}]: section ids must be unique and positions must run 1..{len(sections)} without gaps",
                op=op.index,
                field="sections",
                section_ids=ids,
                positions=positions,
            )
        total = sum(len(section["text"].encode("utf-8", "surrogatepass")) for section in sections)
        if total > MAX_REPORT_BYTES:
            raise limit_exceeded(
                name="report_bytes",
                maximum=MAX_REPORT_BYTES,
                message=f"the report is {total} bytes; the limit is {MAX_REPORT_BYTES}, and nothing was written",
            )
        count = sum(len(section["rows"]) for section in sections)
        if count > MAX_REPORT_ROWS:
            raise limit_exceeded(
                name="report_rows",
                maximum=MAX_REPORT_ROWS,
                message=f"the report names {count} rows; the limit is {MAX_REPORT_ROWS}, and nothing was written",
            )
        for section in sections:
            # Read again even when this call staged the section: the store may have been analyzed again since.
            staged = self.staged_now.get((op.data.get("staging_id", ""), section["section_id"]))
            if staged is None:
                self._check_named_rows(op, section)
            else:
                self._check_named_rows(op, {**section, "row_positions": staged[0]}, reported=staged[1])
            for ref in section["finding_refs"]:
                self._check_ref(op, section["section_id"], "finding", ref)
            for ref in section["candidate_refs"]:
                self._check_ref(op, section["section_id"], "candidate", ref)
            self.require_observations(op, section["observation_ids"], "observation_ids")
        row = self.conn.execute("SELECT MAX(report_no) FROM report WHERE investigation_id=?", (self.inv,)).fetchone()
        report_no = int(row[0] or 0) + 1
        self.conn.execute(
            "INSERT INTO report (investigation_id, report_no, update_no, label) VALUES (?,?,?,?)",
            (self.inv, report_no, self.update_no, op.data["label"]),
        )
        for section in sections:
            self.conn.execute(
                "INSERT INTO report_section (investigation_id, report_no, section_id, position, heading, text, text_sha256) VALUES (?,?,?,?,?,?,?)",
                (
                    self.inv,
                    report_no,
                    section["section_id"],
                    section["position"],
                    section["heading"],
                    section["text"],
                    hashlib.sha256(section["text"].encode("utf-8", "surrogatepass")).hexdigest(),
                ),
            )
            for kind, refs in (("finding", section["finding_refs"]), ("candidate", section["candidate_refs"])):
                for ref in refs:
                    self.conn.execute(
                        "INSERT INTO report_ref (investigation_id, report_no, section_id, entity_kind, entity_id, version, role) VALUES (?,?,?,?,?,?,?)",
                        (self.inv, report_no, section["section_id"], kind, ref["id"], ref["version"], ref["role"]),
                    )
            if section["rows"]:
                self.conn.execute("INSERT INTO report_rows VALUES (?,?,?,?)", (self.inv, report_no, section["section_id"], dump(section["rows"])))
            for observation_id in section["observation_ids"]:
                self.conn.execute(
                    "INSERT INTO report_cite (investigation_id, report_no, section_id, observation_id) VALUES (?,?,?,?)",
                    (self.inv, report_no, section["section_id"], observation_id),
                )
        if "staging_id" in op.data:
            self.conn.execute("DELETE FROM staging WHERE investigation_id=? AND staging_id=?", (self.inv, op.data["staging_id"]))
            self.conn.execute("DELETE FROM staging_rows WHERE investigation_id=? AND staging_id=?", (self.inv, op.data["staging_id"]))
        self.report_no = report_no


def _digest(arguments: dict[str, Any]) -> str:
    material = {key: arguments.get(key) for key in ("kind", "base", "label", "ops")}
    return hashlib.sha256(canonical_json(material)).hexdigest()


def _conflict(conn: sqlite3.Connection, investigation_id: str, latest: int) -> ToolFailure:
    report = latest_report(conn, investigation_id, latest) if latest else None
    return ToolFailure(
        error_code="E_RECORD_CONFLICT",
        message=f"base does not match the latest update ({latest}); nothing was written. Read get_investigation_record view=status, then write again with base={latest}",
        details={"latest_update_no": latest, "latest_report_no": report["report_no"] if report is not None else None},
    )


def _validated_envelope(arguments: dict[str, Any]) -> tuple[str, str, str, int, str | None, list[Any]]:
    """The call's own fields and the size of ``ops``; what each operation says is read only once the call is admitted."""
    size = len(canonical_json(arguments))
    if size > MAX_CALL_BYTES:
        raise limit_exceeded(
            name="call_bytes",
            maximum=MAX_CALL_BYTES,
            message=f"the call is {size} bytes; the limit is {MAX_CALL_BYTES}, and nothing was written; split it over several updates",
        )
    fields = _Fields(-1, arguments)
    investigation_id = fields.ident("investigation_id")
    update_id = fields.text("update_id", limit=64)
    kind = fields.enum("kind", UPDATE_KINDS)
    base = fields.integer("base", minimum=0)
    label = fields.text("label", limit=_ID_LIMIT, required=False)
    raw_ops = arguments["ops"]
    if not isinstance(raw_ops, list) or not raw_ops:
        raise invalid(message="ops must be a non-empty list", field="ops")
    if len(raw_ops) > MAX_OPS:
        raise limit_exceeded(
            name="ops", maximum=MAX_OPS, message=f"ops has {len(raw_ops)} operations; the limit is {MAX_OPS}, and nothing was written"
        )
    assert investigation_id is not None  # noqa: S101 -- required
    assert update_id is not None  # noqa: S101 -- required
    assert kind is not None  # noqa: S101 -- required
    assert base is not None  # noqa: S101 -- required
    return investigation_id, update_id, kind, base, label, raw_ops


def _structure(ops: list[Op], kind: str, base: int) -> None:
    """The rules about the whole batch that need no state."""
    names = [op.name for op in ops]
    if base == 0 and names[0] != "open_investigation":
        raise invalid(message="base 0 starts a new investigation, so the first operation must be open_investigation", field="ops")
    if base > 0 and "open_investigation" in names:
        raise invalid(message="open_investigation belongs to the first update (base 0) only", field="ops")
    if names.count("open_investigation") > 1:
        raise invalid(message="open_investigation appears once", field="ops")
    if "publish_report" in names and names.index("publish_report") != len(names) - 1:
        raise invalid(message="publish_report must be the last operation of an update", op=names.index("publish_report"), field="ops")
    if names.count("publish_report") > 1:
        raise invalid(message="an update publishes one report", field="ops")
    if kind == "followup" and "record_question" not in names:
        raise invalid(message="a followup update carries a record_question for its question", field="ops")
    question_ids = [op.data["question_id"] for op in ops if op.name == "record_question"]
    if len(set(question_ids)) != len(question_ids):
        raise invalid(message="record_question repeats a question_id", field="ops")


def record_investigation(context: McpContext, arguments: dict[str, Any]) -> RecordResult:
    investigation_id, update_id, kind, base, label, raw_ops = _validated_envelope(arguments)
    case_id = arguments["case_id"]
    creation_id = case_creation_operation_id(context.cases_dir, case_id)
    case_dir = context.cases_dir / case_id
    digest = _digest(arguments)
    conn = open_for_write(case_dir, creation_id)
    try:
        with closing(conn):
            return _append(conn, context, case_id, creation_id, investigation_id, update_id, kind, base, label, raw_ops, digest)
    except sqlite3.Error as exc:
        if is_disk_full(exc):
            raise
        raise unavailable(reason="write_failed", message=f"the record could not be written ({type(exc).__name__})") from exc


def _admit(conn: sqlite3.Connection, context: McpContext, identity: tuple[str, str, str, str], base: int, digest: str) -> dict[str, Any] | None:
    """What decides whether a call may write, in the contract's order. Returns the stored result of a call recorded before, else ``None``."""
    case_id, creation_id, investigation_id, update_id = identity
    # 1. a call already recorded answers first, from what it stored, whatever has happened since
    stored = conn.execute("SELECT digest, result FROM updates WHERE investigation_id=? AND update_id=?", (investigation_id, update_id)).fetchone()
    if stored is not None:
        if stored["digest"] != digest:
            raise invalid(message=f"update_id {update_id!r} was already used with another content", field="update_id")
        result: dict[str, Any] = json.loads(stored["result"])
        return result
    require_same_generation(context.cases_dir, case_id, creation_id)
    # 2. base
    latest = latest_update_no(conn, investigation_id)
    if not investigation_exists(conn, investigation_id) and base > 0:
        raise ToolFailure(
            error_code="E_RECORD_NOT_FOUND",
            message=f"investigation {investigation_id!r} does not exist in case {case_id!r}; start it with base 0 and open_investigation",
            details={"investigation_id": investigation_id},
        )
    if base != latest:
        raise _conflict(conn, investigation_id, latest)
    return None


def _append(  # noqa: PLR0913, PLR0917 -- one update is fully described by these
    conn: sqlite3.Connection,
    context: McpContext,
    case_id: str,
    creation_id: str,
    investigation_id: str,
    update_id: str,
    kind: str,
    base: int,
    label: str | None,
    raw_ops: list[Any],
    digest: str,
) -> RecordResult:
    conn.execute("BEGIN IMMEDIATE")
    try:
        replay = _admit(conn, context, (case_id, creation_id, investigation_id, update_id), base, digest)
        if replay is not None:
            conn.execute("ROLLBACK")
            return RecordResult(warnings=[], investigation_id=investigation_id, replayed=True, **replay)
        latest = latest_update_no(conn, investigation_id)
        # 3. the operations: only now is what each one says read and checked, then applied
        ops = [_parse_op(index, raw) for index, raw in enumerate(raw_ops)]
        _structure(ops, kind, base)
        writer = _Writer(conn, context, case_id, investigation_id, latest + 1)
        writer.update_questions = [op.data["question_id"] for op in ops if op.name == "record_question"]
        for op in ops:
            writer.apply(op)
        writer.refuse_rows()
        result: dict[str, Any] = {
            "update_no": writer.update_no,
            "applied": writer.applied,
            "new_versions": writer.new_versions,
            "report_no": writer.report_no,
        }
        conn.execute(
            "INSERT INTO updates (investigation_id, update_no, update_id, digest, result, kind, base, recorded_at, actor, declared_label, server_version) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                investigation_id,
                writer.update_no,
                update_id,
                digest,
                dump(result),
                kind,
                base,
                utc_now(),
                dump({"username": context.actor_username, "origin": context.actor_origin, "client": context.actor_client}),
                label,
                get_version(),
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return RecordResult(warnings=[], investigation_id=investigation_id, replayed=False, **result)
