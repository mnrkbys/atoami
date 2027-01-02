# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``get_investigation_record``: read the investigation record as of an update.

docs/mcp/07-tool-catalog.md「`get_investigation_record`」 is the contract. Every view is built as a whole list first and
paged afterwards under the ``as_of`` the first page fixed, so a write between two pages never changes what the next page
returns; the cursor binds the case generation, the investigation, the view and every argument that selects rows
(docs/design/03-data-model.md 3.8節「読み出しの時点」). Long text is cut at ``max_chars`` and read on with ``field`` and
``char_offset``; nothing is cut by a fixed count.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import TYPE_CHECKING, Any, Literal

from atoami.core.adhoc_jobs import read_job, result_jsonl_path
from atoami.mcp.catalog import case_creation_operation_id
from atoami.mcp.envelopes import Page, PagedEnvelope
from atoami.mcp.errors import ToolFailure
from atoami.mcp.investigation_check import DIAGNOSTICS, run_check
from atoami.mcp.investigation_locator import TOOL_KINDS, check_arguments, reopen_call, validate_locator
from atoami.mcp.investigation_ops import CONFIDENCES, COVERAGE_STATES, invalid, parse_draft_sections
from atoami.mcp.investigation_pins import UNVERIFIABLE, Cache, changed, row_key
from atoami.mcp.investigation_store import (
    current_entities,
    entity_row,
    generation_of,
    investigation_exists,
    latest_report,
    latest_update_no,
    open_for_read,
    report_rows,
    unavailable,
    version_row,
)
from atoami.mcp.paging import CASE_GENERATION, cursor_invalid, decode_cursor, encode_cursor
from atoami.mcp.read_scope import fingerprint
from atoami.mcp.response_size import W_QUERY_PAGE_SIZE_LIMITED, fit_page
from atoami.mcp.row_ref import decode_row_ref
from atoami.mcp.tools import resolve_limit

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

NAME = "get_investigation_record"
VIEWS = ("investigations", "status", "reports", "report", "questions", "changes", "findings", "observations", "candidates", "coverage", "check")
_LIST_CHARS = 500
_DETAIL_CHARS = 4000
_MAX_CHARS = 20_000
_ENTITY_VIEWS = {"findings": "finding", "observations": "observation", "candidates": "candidate", "coverage": "coverage"}
#: The arguments that select rows; the cursor binds them.
_BOUND = (
    "investigation_id",
    "view",
    "as_of",
    "from_report",
    "report_no",
    "section_id",
    "id",
    "version",
    "ids",
    "field",
    "host_id",
    "confidence",
    "state",
    "entity_kind",
    "include_withdrawn",
    "sections",
    "category",
)


class RecordViewResult(PagedEnvelope):
    as_of: int
    latest_update_no: int
    latest_report_no: int | None
    content_trust: Literal["untrusted_evidence"]


def not_found(*, message: str, **details: Any) -> ToolFailure:  # noqa: ANN401 -- details are whatever lets the caller correct the call
    return ToolFailure(error_code="E_RECORD_NOT_FOUND", message=message, details=details)


# --- cutting long text -----------------------------------------------------------------------------------------


def _text_of(value: Any) -> str:  # noqa: ANN401 -- any JSON value
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _shaped(body: dict[str, Any], limit: int) -> tuple[dict[str, Any], dict[str, int]]:
    """``body`` with every field longer than ``limit`` characters cut, and the full lengths of the cut fields."""
    shaped: dict[str, Any] = {}
    cut: dict[str, int] = {}
    for name, value in body.items():
        if value is None or isinstance(value, (bool, int, float)):
            shaped[name] = value
            continue
        text = _text_of(value)
        if len(text) > limit:
            shaped[name] = text[:limit]
            cut[name] = len(text)
        else:
            shaped[name] = value
    return shaped, cut


def _with_cut(item: dict[str, Any], cut: dict[str, int]) -> dict[str, Any]:
    if cut:
        item["truncated"] = cut
    return item


def _slice(entity: dict[str, Any], value: Any, field: str, offset: int, limit: int) -> dict[str, Any]:  # noqa: ANN401 -- any JSON value
    """The part of one long field from ``offset``, with where the next part starts."""
    text = _text_of(value)
    part = text[offset : offset + limit]
    end = offset + len(part)
    return {
        **entity,
        "field": field,
        "total_chars": len(text),
        "char_offset": offset,
        "text": part,
        "next_char_offset": end if end < len(text) else None,
    }


# --- the arguments -----------------------------------------------------------------------------------------------


def _int(arguments: dict[str, Any], name: str, minimum: int) -> int | None:
    value = arguments.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise invalid(message=f"{name} must be an integer of at least {minimum}", field=name)
    return int(value)


class _Request:
    """The arguments of one call, checked against the view, and the point of the record they resolve to."""

    def __init__(self, context: McpContext, arguments: dict[str, Any]) -> None:
        self.arguments = arguments
        self.view = arguments.get("view", "status")
        self.investigation_id: str | None = arguments.get("investigation_id")
        self.limit = resolve_limit(context, arguments)
        max_chars = _int(arguments, "max_chars", 1)
        if max_chars is not None and max_chars > _MAX_CHARS:
            raise invalid(message=f"max_chars is at most {_MAX_CHARS}", field="max_chars")
        self.max_chars_given = max_chars
        self.char_offset = _int(arguments, "char_offset", 0) or 0
        self.field = arguments.get("field")
        self.id = arguments.get("id")
        self.version = _int(arguments, "version", 1)
        self.ids: list[str] = arguments.get("ids") or []
        if len(self.ids) > 100:  # noqa: PLR2004 -- the contract's bound
            raise invalid(message="ids takes at most 100 ids", field="ids")
        self.as_of_given = _int(arguments, "as_of", 1)
        self.from_report = _int(arguments, "from_report", 0)
        self.report_no = _int(arguments, "report_no", 1)
        self.section_id = arguments.get("section_id")
        self.sections: list[dict[str, Any]] | None = arguments.get("sections")
        self.category = arguments.get("category")
        self.include_withdrawn = bool(arguments.get("include_withdrawn", False))
        self.as_of = 0
        self.start = 0
        self.offset = 0
        #: What a cursor pinned: the update number, or for ``investigations`` the file-wide high-water mark of the updates.
        self.pinned: int | None = None
        #: Store generations read so far in this call, by ``capability/host/artifact``, so many cited rows of one store open it once.
        self.generations: Cache = {}
        self._check_combination()

    @property
    def max_chars(self) -> int:
        if self.max_chars_given is not None:
            return self.max_chars_given
        return _DETAIL_CHARS if (self.view == "report" or self.id is not None or self.ids) else _LIST_CHARS

    def _check_combination(self) -> None:
        view, arguments = self.view, self.arguments
        if view not in VIEWS:
            raise invalid(message=f"view must be one of {list(VIEWS)}", field="view", valid_views=list(VIEWS))
        if view != "investigations" and not self.investigation_id:
            raise invalid(message=f"view {view} needs investigation_id; list them with view investigations", field="investigation_id")
        only = {"section_id": {"report"}, "sections": {"check"}, "category": {"check"}, "report_no": {"report", "check"}}
        for name, views in only.items():
            if name in arguments and view not in views:
                raise invalid(message=f"{name} belongs to view {sorted(views)}, not {view}", field=name)
        if ("field" in arguments or "char_offset" in arguments) and not (self.id or self.section_id):
            raise invalid(
                message="field and char_offset continue one long field, so name it with id (and version), or section_id for a report section",
                field="field",
            )

    def bound(self) -> dict[str, Any]:
        return {name: self.arguments.get(name) for name in _BOUND if name in self.arguments}


def _resolve_point(request: _Request, conn: sqlite3.Connection) -> int:
    """Fix ``as_of`` (the cursor's if there is one) and the start of the change window; return the latest update number."""
    investigation_id = request.investigation_id
    assert investigation_id is not None  # noqa: S101 -- checked by the request
    latest = latest_update_no(conn, investigation_id)
    pinned = request.pinned
    request.as_of = pinned if pinned is not None else (request.as_of_given if request.as_of_given is not None else latest)
    if request.as_of > latest:
        raise not_found(
            message=f"as_of {request.as_of} is beyond the latest update ({latest}) of investigation {investigation_id!r}",
            investigation_id=investigation_id,
            latest_update_no=latest,
        )
    if request.from_report is not None:
        if request.from_report == 0:
            request.start = 0
        else:
            row = conn.execute(
                "SELECT update_no FROM report WHERE investigation_id=? AND report_no=?", (investigation_id, request.from_report)
            ).fetchone()
            if row is None:
                raise not_found(
                    message=f"investigation {investigation_id!r} has no report {request.from_report}",
                    investigation_id=investigation_id,
                    report_no=request.from_report,
                )
            request.start = int(row["update_no"])
            if request.start > request.as_of:
                raise invalid(
                    message=f"report {request.from_report} was saved at update {request.start}, after as_of {request.as_of}", field="from_report"
                )
    return latest


# --- the views --------------------------------------------------------------------------------------------------


def _reopen(  # noqa: PLR0913, PLR0917 -- one marker is fully described by these
    context: McpContext,
    conn: sqlite3.Connection,
    inv: str,
    row: sqlite3.Row,
    stored: dict[str, Any],
    case_id: str,
    generations: Cache,
) -> dict[str, Any]:
    """The call that reads a cited place again, or why it cannot be built or no longer reads the same thing.

    The record stays readable whatever the reason: a renamed or removed tool, a locator shape the server no longer takes, a normalized
    store re-analyzed since the row was read, an ad-hoc result deleted since.
    """
    tool, host_id, artifact_id = stored["tool"], stored["host_id"], stored["artifact_id"]
    reason = None
    locator: dict[str, Any] = {}
    if tool not in TOOL_KINDS:
        reason = "tool_unknown"
    else:
        try:
            locator = validate_locator(tool, stored["locator"], host_id=host_id, artifact_id=artifact_id)
            check_arguments(context, tool, locator, stored["arguments"], case_id=case_id)
        except ToolFailure:
            reason = "locator_shape_mismatch"
    if reason is None and locator["kind"] == "row":
        reason = _store_changed(context, case_id, host_id, artifact_id, locator, generations)
    if reason is None and locator["kind"] != "row":
        reason = changed(context, case_id, tool, locator, stored["arguments"], stored.get("pinned"), generations)
    if (
        reason is None
        and locator["kind"] == "adhoc_row"
        and not _adhoc_result_exists(context.cases_dir / case_id, stored["arguments"]["operation_id"])
    ):
        reason = "adhoc_result_deleted"
    if reason == UNVERIFIABLE:
        # The pin could not be checked now (an unreadable or untrusted table): the call is still the one cited, and the reader is told.
        return {
            "available": True,
            **reopen_call(locator, tool=tool, case_id=case_id, host_id=host_id, artifact_id=artifact_id, arguments=stored["arguments"]),
            "pin": "unverifiable",
        }
    if reason is not None:
        written = conn.execute("SELECT server_version FROM updates WHERE investigation_id=? AND update_no=?", (inv, row["update_no"])).fetchone()
        return {"available": False, "reason": reason, "written_by_version": written["server_version"] if written is not None else None}
    return {
        "available": True,
        **reopen_call(locator, tool=tool, case_id=case_id, host_id=host_id, artifact_id=artifact_id, arguments=stored["arguments"]),
    }


def _adhoc_result_exists(case_dir: Path, operation_id: str) -> bool:
    """The condition ``get_adhoc_result`` itself uses: the job is recorded and its result file is there."""
    return read_job(case_dir, operation_id) is not None and result_jsonl_path(case_dir, operation_id).is_file()


def _store_changed(  # noqa: PLR0913, PLR0917 -- one store is fully named by these
    context: McpContext, case_id: str, host_id: str, artifact_id: str, locator: dict[str, Any], generations: Cache
) -> str | None:
    """``store_generation_changed`` when the store a cited row was read from is not the generation the row's ``_ref`` names now.

    A store that cannot be fingerprinted (an analysis is writing it) leaves the marker off: the question is unanswered, not answered no.
    """
    key = row_key(locator["capability"], host_id, artifact_id)
    if key not in generations:
        try:
            generations[key] = fingerprint(context, case_id, locator["capability"], host_id, artifact_id).get(f"{host_id}/{artifact_id}")
        except ToolFailure:
            generations[key] = None
    current = generations[key]
    if current is None:
        return None
    return "store_generation_changed" if current != decode_row_ref(locator["ref"]).generation else None


def _entity_item(  # noqa: PLR0913, PLR0917 -- one item is fully described by these
    context: McpContext,
    conn: sqlite3.Connection,
    inv: str,
    row: sqlite3.Row,
    limit: int,
    case_id: str | None = None,
    generations: Cache | None = None,
) -> dict[str, Any]:
    """One entity version as an item; an observation also carries ``reopen``."""
    stored = json.loads(row["body"])
    body, cut = _shaped(stored, limit)
    item = {
        "id": row["entity_id"],
        "version": row["version"],
        "update_no": row["update_no"],
        "withdrawn": bool(row["withdrawn"]),
        "reason": row["reason"],
        "body": body,
    }
    if case_id is not None and row["kind"] == "observation":
        item["reopen"] = _reopen(context, conn, inv, row, stored, case_id, generations if generations is not None else {})
    return _with_cut(item, cut)


def _matches(request: _Request, kind: str, row: sqlite3.Row) -> bool:
    body = json.loads(row["body"])
    arguments = request.arguments
    host = arguments.get("host_id")
    if host is not None and host != body.get("host_id") and host not in body.get("hosts", []):
        return False
    if arguments.get("confidence") is not None and body.get("confidence") != arguments["confidence"]:
        return False
    state = arguments.get("state")
    if state is not None:
        actual = body.get("state") if kind == "coverage" else ("resolved" if "resolved_by" in body else "unresolved")
        if actual != state:
            return False
    return True


def _entities(context: McpContext, conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    kind = _ENTITY_VIEWS[request.view]
    inv = request.investigation_id
    assert inv is not None  # noqa: S101 -- checked by the request
    if request.id is not None:
        row = (
            version_row(conn, inv, kind, request.id, request.version)
            if request.version is not None
            else entity_row(conn, inv, kind, request.id, request.as_of)
        )
        if row is None or row["update_no"] > request.as_of:
            raise not_found(
                message=f"no {kind} {request.id!r}" + (f" version {request.version}" if request.version else ""), investigation_id=inv, id=request.id
            )
        if request.field is not None:
            body = json.loads(row["body"])
            if request.field not in body:
                raise invalid(
                    message=f"{kind} {request.id!r} has no field {request.field!r}; fields: {sorted(body)}", field="field", valid_fields=sorted(body)
                )
            return [
                _slice(
                    {"entity_kind": kind, "id": row["entity_id"], "version": row["version"]},
                    body[request.field],
                    request.field,
                    request.char_offset,
                    request.max_chars,
                )
            ]
        return [_entity_item(context, conn, inv, row, request.max_chars, request.arguments["case_id"], request.generations)]
    rows = current_entities(conn, inv, kind, request.as_of)
    if request.ids:
        wanted = set(request.ids)
        found = {row["entity_id"] for row in rows}
        missing = sorted(wanted - found)
        if missing:
            raise not_found(message=f"no {kind} with the ids {missing}", investigation_id=inv, ids=missing)
        rows = [row for row in rows if row["entity_id"] in wanted]
    return [
        _entity_item(context, conn, inv, row, request.max_chars, request.arguments["case_id"], request.generations)
        for row in rows
        if (request.include_withdrawn or not row["withdrawn"] or request.ids) and _matches(request, kind, row)
    ]


def _status(conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    inv = request.investigation_id
    assert inv is not None  # noqa: S101 -- checked by the request
    v = request.as_of
    title = conn.execute("SELECT title FROM investigation WHERE investigation_id=?", (inv,)).fetchone()["title"]
    counts: dict[str, Any] = {}
    for kind in ("observation", "finding", "candidate", "coverage"):
        rows = current_entities(conn, inv, kind, v)
        live = [row for row in rows if not row["withdrawn"]]
        if kind == "candidate":
            unresolved = sum(1 for row in live if "resolved_by" not in json.loads(row["body"]))
            counts[kind] = {"unresolved": unresolved, "resolved": len(live) - unresolved, "withdrawn": len(rows) - len(live)}
        elif kind == "coverage":
            states: dict[str, int] = {}
            for row in live:
                state = json.loads(row["body"]).get("state")
                states[state] = states.get(state, 0) + 1
            counts[kind] = states
        else:
            counts[kind] = {"live": len(live), "withdrawn": len(rows) - len(live)}
    last = conn.execute("SELECT * FROM updates WHERE investigation_id=? AND update_no<=? ORDER BY update_no DESC LIMIT 1", (inv, v)).fetchone()
    report = latest_report(conn, inv, v)
    since = report["update_no"] if report is not None else 0
    kinds: dict[str, int] = {}
    for row in conn.execute(
        "SELECT kind, COUNT(*) AS n FROM updates WHERE investigation_id=? AND update_no>? AND update_no<=? GROUP BY kind", (inv, since, v)
    ):
        kinds[row["kind"]] = row["n"]
    question_ids = [
        row["question_id"]
        for row in conn.execute(
            "SELECT question_id FROM question WHERE investigation_id=? AND update_no=? ORDER BY question_id", (inv, last["update_no"])
        )
    ]
    staging = (
        []
        if request.as_of_given is not None
        else [
            {"staging_id": row["staging_id"], "sections": row["n"]}
            for row in conn.execute(
                "SELECT staging_id, COUNT(*) AS n FROM staging WHERE investigation_id=? GROUP BY staging_id ORDER BY staging_id", (inv,)
            )
        ]
    )
    return [
        {
            "investigation_id": inv,
            "title": title,
            "counts": counts,
            "last_update": {"update_no": last["update_no"], "recorded_at": last["recorded_at"], "kind": last["kind"], "question_ids": question_ids},
            "latest_report_no": report["report_no"] if report is not None else None,
            "updates_since_latest_report": {"count": sum(kinds.values()), "kinds": kinds},
            "staging": staging,
        }
    ]


def _high_water(conn: sqlite3.Connection) -> int:
    """The newest update of any investigation in the file, by the file's own row order: one point for the whole list."""
    return int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM updates").fetchone()[0])


def _investigations(conn: sqlite3.Connection, high_water: int) -> list[dict[str, Any]]:
    items = []
    for row in conn.execute(
        "SELECT i.* FROM investigation i WHERE (SELECT MIN(rowid) FROM updates u WHERE u.investigation_id=i.investigation_id) <= ? ORDER BY i.investigation_id",
        (high_water,),
    ):
        latest = int(
            conn.execute(
                "SELECT MAX(update_no) FROM updates WHERE investigation_id=? AND rowid<=?", (row["investigation_id"], high_water)
            ).fetchone()[0]
        )
        report = latest_report(conn, row["investigation_id"], latest)
        items.append(
            {
                "investigation_id": row["investigation_id"],
                "title": row["title"],
                "created_update_no": row["created_update_no"],
                "latest_update_no": latest,
                "latest_report_no": report["report_no"] if report is not None else None,
            }
        )
    return items


def _reports(conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    inv = request.investigation_id
    rows = conn.execute(
        "SELECT * FROM report WHERE investigation_id=? AND update_no>? AND update_no<=? ORDER BY report_no", (inv, request.start, request.as_of)
    ).fetchall()
    items = []
    for row in rows:
        sums = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(text)), 0) AS chars FROM report_section WHERE investigation_id=? AND report_no=?",
            (inv, row["report_no"]),
        ).fetchone()
        update = conn.execute("SELECT recorded_at, kind FROM updates WHERE investigation_id=? AND update_no=?", (inv, row["update_no"])).fetchone()
        items.append(
            {
                "report_no": row["report_no"],
                "update_no": row["update_no"],
                "label": row["label"],
                "sections": sums["n"],
                "chars": sums["chars"],
                "recorded_at": update["recorded_at"],
                "update_kind": update["kind"],
            }
        )
    return items


def _chosen_report(conn: sqlite3.Connection, request: _Request) -> sqlite3.Row:
    inv = request.investigation_id
    assert inv is not None  # noqa: S101 -- checked by the request
    if request.report_no is not None:
        row = conn.execute("SELECT * FROM report WHERE investigation_id=? AND report_no=?", (inv, request.report_no)).fetchone()
        if row is None or row["update_no"] > request.as_of:
            raise not_found(
                message=f"investigation {inv!r} has no report {request.report_no} as of update {request.as_of}",
                investigation_id=inv,
                report_no=request.report_no,
            )
        return row
    row = latest_report(conn, inv, request.as_of)
    if row is None:
        raise not_found(message=f"investigation {inv!r} has no saved report as of update {request.as_of}", investigation_id=inv)
    return row


def _report_field(request: _Request, report_no: int, text: str, named: list[dict[str, Any]]) -> dict[str, Any]:
    """The rest of one section's long field: its text, or the rows it names."""
    if request.field not in {"text", "rows"}:
        raise invalid(message="a report section's long fields are text and rows", field="field")
    entity = {"report_no": report_no, "section_id": request.section_id}
    value = text if request.field == "text" else named
    return _slice(entity, value, request.field, request.char_offset, request.max_chars)


def _report(conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    inv = request.investigation_id
    assert inv is not None  # noqa: S101 -- checked by the request
    report = _chosen_report(conn, request)
    sections = conn.execute(
        "SELECT * FROM report_section WHERE investigation_id=? AND report_no=? ORDER BY position", (inv, report["report_no"])
    ).fetchall()
    named = report_rows(conn, inv, report["report_no"])
    if request.section_id is not None:
        sections = [row for row in sections if row["section_id"] == request.section_id]
        if not sections:
            raise not_found(
                message=f"report {report['report_no']} has no section {request.section_id!r}", investigation_id=inv, section_id=request.section_id
            )
        if request.field is not None:
            return [_report_field(request, report["report_no"], sections[0]["text"], named.get(request.section_id, []))]
    items = []
    for row in sections:
        refs = [
            {"entity_kind": ref["entity_kind"], "id": ref["entity_id"], "version": ref["version"], "role": ref["role"]}
            for ref in conn.execute(
                "SELECT * FROM report_ref WHERE investigation_id=? AND report_no=? AND section_id=? ORDER BY entity_kind, entity_id, version",
                (inv, report["report_no"], row["section_id"]),
            )
        ]
        cites = [
            c["observation_id"]
            for c in conn.execute(
                "SELECT observation_id FROM report_cite WHERE investigation_id=? AND report_no=? AND section_id=? ORDER BY observation_id",
                (inv, report["report_no"], row["section_id"]),
            )
        ]
        text = row["text"]
        item = {
            "report_no": report["report_no"],
            "section_id": row["section_id"],
            "position": row["position"],
            "heading": row["heading"],
            "text": text[: request.max_chars],
            "refs": refs,
            "observation_ids": cites,
        }
        cut = {"text": len(text)} if len(text) > request.max_chars else {}
        rows = named.get(row["section_id"])
        if rows:
            # Whole entries only: half of a ref names nothing. A cut list is read whole with field="rows".
            kept = len(rows)
            while kept and len(_text_of(rows[:kept])) > request.max_chars:
                kept -= 1
            item["rows"] = rows[:kept]
            if kept < len(rows):
                cut["rows"] = len(_text_of(rows))
        items.append(_with_cut(item, cut))
    return items


def _questions(conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    inv = request.investigation_id
    start = request.start if request.from_report is not None else 0
    rows = conn.execute(
        "SELECT * FROM question WHERE investigation_id=? AND update_no>? AND update_no<=? ORDER BY update_no, question_id",
        (inv, start, request.as_of),
    ).fetchall()
    if request.id is not None:
        rows = [row for row in rows if row["question_id"] == request.id]
        if not rows:
            raise not_found(message=f"no question {request.id!r} as of update {request.as_of}", investigation_id=inv, id=request.id)
        if request.field is not None:
            if request.field not in {"question", "answer"}:
                raise invalid(message="a question's long fields are question and answer", field="field")
            return [_slice({"question_id": request.id}, rows[0][request.field], request.field, request.char_offset, request.max_chars)]
    items = []
    for row in rows:
        changes = [
            {"entity_kind": c["entity_kind"], "id": c["entity_id"], "change_kind": c["change_kind"], "version": c["to_version"]}
            for c in conn.execute(
                "SELECT * FROM change WHERE investigation_id=? AND question_id=? AND update_no<=? ORDER BY change_no",
                (inv, row["question_id"], request.as_of),
            )
        ]
        question, cut_q = _shaped({"question": row["question"], "answer": row["answer"]}, request.max_chars)
        items.append(
            _with_cut(
                {"question_id": row["question_id"], "update_no": row["update_no"], "report_no": row["report_no"], **question, "changes": changes},
                cut_q,
            )
        )
    return items


def _changes(conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    inv = request.investigation_id
    start = request.start
    if request.from_report is None:
        report = latest_report(conn, inv, request.as_of) if inv else None
        start = int(report["update_no"]) if report is not None else 0
    rows = conn.execute(
        "SELECT * FROM change WHERE investigation_id=? AND update_no>? AND update_no<=? ORDER BY change_no", (inv, start, request.as_of)
    ).fetchall()
    arguments = request.arguments
    items = []
    for row in rows:
        if arguments.get("entity_kind") is not None and row["entity_kind"] != arguments["entity_kind"]:
            continue
        if request.id is not None and row["entity_id"] != request.id:
            continue

        def side(version: int | None, kind: str = row["entity_kind"], entity_id: str = row["entity_id"]) -> dict[str, Any] | None:
            if version is None:
                return None
            version_data = version_row(conn, inv or "", kind, entity_id, version)
            assert version_data is not None  # noqa: S101 -- a change names versions that exist
            body, cut = _shaped(json.loads(version_data["body"]), request.max_chars)
            return _with_cut(
                {"entity_kind": kind, "id": entity_id, "version": version, "withdrawn": bool(version_data["withdrawn"]), "body": body}, cut
            )

        items.append(
            {
                "update_no": row["update_no"],
                "question_id": row["question_id"],
                "entity_kind": row["entity_kind"],
                "entity_id": row["entity_id"],
                "change_kind": row["change_kind"],
                "reason": row["reason"],
                "evidence_ids": json.loads(row["evidence_ids"]),
                "sections": json.loads(row["sections"]),
                "before": side(row["from_version"]) if row["change_kind"] != "unchanged" else None,
                "after": side(row["to_version"]),
            }
        )
    return items


def _check(conn: sqlite3.Connection, request: _Request) -> list[dict[str, Any]]:
    inv = request.investigation_id
    assert inv is not None  # noqa: S101 -- checked by the request
    if request.sections is not None:
        update_no = request.as_of
        previous = latest_report(conn, inv, update_no)
        sections = parse_draft_sections(request.sections)
        hashes = texts = None
        if sections and all(isinstance(section.get("text"), str) for section in sections):
            texts = {section["section_id"]: section["text"] for section in sections}
            hashes = {section["section_id"]: hashlib.sha256(section["text"].encode("utf-8", "surrogatepass")).hexdigest() for section in sections}
        report_no = None
    else:
        report = _chosen_report(conn, request)
        update_no = int(report["update_no"])
        previous = conn.execute(
            "SELECT * FROM report WHERE investigation_id=? AND report_no<? ORDER BY report_no DESC LIMIT 1", (inv, report["report_no"])
        ).fetchone()
        sections = []
        for row in conn.execute(
            "SELECT * FROM report_section WHERE investigation_id=? AND report_no=? ORDER BY position", (inv, report["report_no"])
        ):
            refs = conn.execute(
                "SELECT * FROM report_ref WHERE investigation_id=? AND report_no=? AND section_id=?", (inv, report["report_no"], row["section_id"])
            ).fetchall()
            cites = [
                c["observation_id"]
                for c in conn.execute(
                    "SELECT observation_id FROM report_cite WHERE investigation_id=? AND report_no=? AND section_id=?",
                    (inv, report["report_no"], row["section_id"]),
                )
            ]
            sections.append(
                {
                    "section_id": row["section_id"],
                    "observation_ids": cites,
                    "finding_refs": [
                        {"id": r["entity_id"], "version": r["version"], "role": r["role"]} for r in refs if r["entity_kind"] == "finding"
                    ],
                    "candidate_refs": [
                        {"id": r["entity_id"], "version": r["version"], "role": r["role"]} for r in refs if r["entity_kind"] == "candidate"
                    ],
                }
            )
        named = report_rows(conn, inv, report["report_no"])
        for section in sections:
            section["rows"] = named.get(section["section_id"], [])
        hashes = {
            row["section_id"]: row["text_sha256"]
            for row in conn.execute(
                "SELECT section_id, text_sha256 FROM report_section WHERE investigation_id=? AND report_no=?", (inv, report["report_no"])
            )
        }
        texts = {
            row["section_id"]: row["text"]
            for row in conn.execute(
                "SELECT section_id, text FROM report_section WHERE investigation_id=? AND report_no=?", (inv, report["report_no"])
            )
        }
        report_no = int(report["report_no"])
    result = run_check(
        conn,
        inv,
        update_no=update_no,
        previous=previous,
        sections=sections,
        text_hashes=hashes,
        texts=texts,
        saved_report_no=report_no,
        later_until=request.as_of,
    )
    diagnostics = result["diagnostics"]
    if request.category is not None:
        if request.category not in DIAGNOSTICS:
            raise invalid(message=f"category must be one of {list(DIAGNOSTICS)}", field="category", valid_categories=list(DIAGNOSTICS))
        return [{"category": request.category, **entry} for entry in diagnostics[request.category]]
    return [
        {
            "report_no": report_no,
            "checked_as_of_update": update_no,
            "previous_report_no": previous["report_no"] if previous is not None else None,
            "diagnostics": {name: {"total": len(entries), "examples": entries[:5]} for name, entries in diagnostics.items()},
            "later_changes": result["later_changes"],
            "not_checked": result["not_checked"],
        }
    ]


_BUILDERS = {
    "status": _status,
    "reports": _reports,
    "report": _report,
    "questions": _questions,
    "changes": _changes,
    "check": _check,
}


def _validate_shapes(request: _Request) -> None:
    arguments = request.arguments
    if "confidence" in arguments and arguments["confidence"] not in CONFIDENCES:
        raise invalid(message=f"confidence must be one of {list(CONFIDENCES)}", field="confidence")
    if request.view == "coverage" and "state" in arguments and arguments["state"] not in COVERAGE_STATES:
        raise invalid(message=f"state must be one of {list(COVERAGE_STATES)}", field="state")


def get_investigation_record(context: McpContext, arguments: dict[str, Any]) -> RecordViewResult:
    request = _Request(context, arguments)
    _validate_shapes(request)
    creation_id = case_creation_operation_id(context.cases_dir, arguments["case_id"])
    case_dir = context.cases_dir / arguments["case_id"]
    generation = generation_of(creation_id)
    _read_cursor(request, generation)
    conn = open_for_read(case_dir, creation_id)
    if conn is None:
        if request.view == "investigations":
            return _page(request, [], 0, None, 0, generation, context)
        raise not_found(
            message=f"case {arguments['case_id']!r} has no investigation record yet; start one with record_investigation",
            investigation_id=request.investigation_id,
        )
    try:
        if request.view == "investigations":
            pin = request.pinned if request.pinned is not None else _high_water(conn)
            return _page(request, _investigations(conn, pin), 0, None, 0, generation, context, pin=pin)
        if not investigation_exists(conn, request.investigation_id or ""):
            raise not_found(
                message=f"investigation {request.investigation_id!r} does not exist in case {arguments['case_id']!r}",
                investigation_id=request.investigation_id,
            )
        latest = _resolve_point(request, conn)
        report = latest_report(conn, request.investigation_id or "", latest)
        latest_report_no = int(report["report_no"]) if report is not None else None
        items = _entities(context, conn, request) if request.view in _ENTITY_VIEWS else _BUILDERS[request.view](conn, request)
        return _page(request, items, latest, latest_report_no, request.as_of, generation, context)
    except sqlite3.Error as exc:
        raise unavailable(reason="corrupt", message=f"the file cannot be read ({type(exc).__name__})") from exc
    finally:
        conn.close()


def _read_cursor(request: _Request, generation: str) -> None:
    """Take the position a cursor pinned, before anything else is looked up: a cursor of an older case generation is refused for that
    reason, whatever the new case holds."""
    cursor_value = request.arguments.get("cursor")
    if cursor_value is None:
        return
    cursor = decode_cursor(cursor_value, tool=NAME, query=request.bound())
    if cursor.generation != generation:
        raise cursor_invalid(CASE_GENERATION)
    pinned_text, _, offset_text = cursor.after.partition(":")
    request.pinned, request.offset = int(pinned_text), int(offset_text)


def _page(  # noqa: PLR0913, PLR0917 -- one page is fully described by these
    request: _Request,
    items: list[dict[str, Any]],
    latest: int,
    latest_report_no: int | None,
    as_of: int,
    generation: str,
    context: McpContext,
    *,
    pin: int | None = None,
) -> RecordViewResult:
    page = items[request.offset : request.offset + request.limit]

    def build(count: int) -> RecordViewResult:
        shown = page[:count]
        end = request.offset + len(shown)
        has_more = end < len(items)
        cursor = (
            encode_cursor(tool=NAME, query=request.bound(), generation=generation, after=f"{pin if pin is not None else as_of}:{end}")
            if has_more
            else None
        )
        limited = count < len(page)
        return RecordViewResult(
            warnings=[W_QUERY_PAGE_SIZE_LIMITED] if limited else [],
            items=shown,
            page=Page(limit=request.limit, next_cursor=cursor),
            as_of=as_of,
            latest_update_no=latest,
            latest_report_no=latest_report_no,
            content_trust="untrusted_evidence",
        )

    return fit_page(len(page), build, context.mcp_config.mcp.query.max_response_chars)
