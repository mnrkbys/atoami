# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The report check of ``get_investigation_record`` (``view: check``).

docs/mcp/07-tool-catalog.md「`get_investigation_record`」 lists the diagnostics. The check reads the section references a
report saved (or a draft the caller passes), with their roles, and the record as of the update that saved the report. It
never reads the prose, so what it can say is limited to what was written: a finding never recorded, and a section whose
prose disagrees with its ids, are not seen, and a correct id on an unrelated section raises nothing.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atoami.mcp.investigation_store import current_entities, version_row
from atoami.report.markup import markers

if TYPE_CHECKING:
    import sqlite3

#: The diagnostic names, in the order the result lists them.
DIAGNOSTICS = (
    "missing",
    "candidate_missing",
    "unknown",
    "stale",
    "duplicate",
    "withdrawn_referenced",
    "note_without_withdrawal",
    "change_unreferenced",
    "one_sided_open",
    "coverage_open",
    "evidence_missing",
    "undeclared_change",
    "unresolved_marker",
)

_CHANGED = ("new", "strengthen", "correct", "weaken")


def _states(conn: sqlite3.Connection, investigation_id: str, kind: str, as_of: int) -> dict[str, sqlite3.Row]:
    return {row["entity_id"]: row for row in current_entities(conn, investigation_id, kind, as_of)}


def _told_before(conn: sqlite3.Connection, investigation_id: str, finding_id: str, update_no: int) -> bool:
    """Whether the user was told of the finding before ``update_no``: a report asserted it, or a recorded answer stated it."""
    asserted = conn.execute(
        """
        SELECT 1 FROM report_ref r JOIN report p ON p.investigation_id=r.investigation_id AND p.report_no=r.report_no
        WHERE r.investigation_id=? AND r.entity_kind='finding' AND r.entity_id=? AND r.role='assert' AND p.update_no<? LIMIT 1
        """,
        (investigation_id, finding_id, update_no),
    ).fetchone()
    if asserted is not None:
        return True
    answered = conn.execute(
        """
        SELECT 1 FROM change WHERE investigation_id=? AND entity_kind='finding' AND entity_id=? AND question_id IS NOT NULL
          AND change_kind IN ('new','strengthen','correct','weaken','unchanged') AND update_no<? LIMIT 1
        """,
        (investigation_id, finding_id, update_no),
    ).fetchone()
    return answered is not None


def _text_hashes(conn: sqlite3.Connection, investigation_id: str, report_no: int) -> dict[str, str]:
    rows = conn.execute(
        "SELECT section_id, text_sha256 FROM report_section WHERE investigation_id=? AND report_no=?", (investigation_id, report_no)
    ).fetchall()
    return {row["section_id"]: row["text_sha256"] for row in rows}


def _unresolved_markers(  # noqa: PLR0913, PLR0917 -- the sections, their texts and the record state they are judged against
    conn: sqlite3.Connection,
    investigation_id: str,
    sections: list[dict[str, Any]],
    texts: dict[str, str],
    observations: dict[str, sqlite3.Row],
    update_no: int,
) -> list[dict[str, Any]]:
    """The markers ``export-report`` would leave as text: the same positions and the same citations (ADR-0315)."""
    entries: list[dict[str, Any]] = []
    for section in sections:
        section_id = section["section_id"]
        cited: set[str] = set(section.get("observation_ids", []))
        for kind, key in (("finding", "finding_refs"), ("candidate", "candidate_refs")):
            for ref in section.get(key, []):
                version = version_row(conn, investigation_id, kind, ref["id"], int(ref["version"]))
                if version is not None and version["update_no"] <= update_no:  # a reference to nothing is reported as unknown
                    cited.update(json.loads(version["body"]).get("observation_ids", []))
        marks = {row["mark"] for row in section.get("rows", [])}
        entries.extend(
            {"section_id": section_id, "mark": mark, "reason": "not_named"} for mark in markers(texts[section_id], "row") if mark not in marks
        )
        for observation_id in markers(texts[section_id]):
            reason = "not_recorded" if observation_id not in observations else None if observation_id in cited else "not_cited"
            if reason is not None:
                entries.append({"section_id": section_id, "observation_id": observation_id, "reason": reason})
    return entries


def run_check(  # noqa: C901, PLR0912, PLR0913, PLR0915 -- one pass per diagnostic over the same loaded state
    conn: sqlite3.Connection,
    investigation_id: str,
    *,
    update_no: int,
    previous: sqlite3.Row | None,
    sections: list[dict[str, Any]],
    text_hashes: dict[str, str] | None,
    texts: dict[str, str] | None,
    saved_report_no: int | None,
    later_until: int | None = None,
) -> dict[str, Any]:
    """Judge ``sections`` against the record as of ``update_no``.

    ``previous`` is the report before this one (``None`` for the first); ``text_hashes`` maps a section id to the SHA-256 of
    its text and ``texts`` to the text itself; both are ``None`` when the draft carries no text, in which case
    ``undeclared_change`` and ``unresolved_marker`` are not checked.
    """
    findings = _states(conn, investigation_id, "finding", update_no)
    candidates = _states(conn, investigation_id, "candidate", update_no)
    observations = _states(conn, investigation_id, "observation", update_no)
    coverage = _states(conn, investigation_id, "coverage", update_no)
    previous_update = int(previous["update_no"]) if previous is not None else 0
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in DIAGNOSTICS}

    refs: list[tuple[str, str, str, int, str]] = [
        (section["section_id"], kind, ref["id"], int(ref["version"]), ref["role"])
        for section in sections
        for kind, key in (("finding", "finding_refs"), ("candidate", "candidate_refs"))
        for ref in section.get(key, [])
    ]
    #: Only a valid reference counts as stating a judgment (an assert of the latest, live version) or as explaining a change (a note
    #: on a withdrawn or replaced version); a reference that is wrong is reported and counts for nothing.
    asserted: dict[str, list[str]] = {}
    noted: set[str] = set()
    cited_candidates: set[str] = set()
    for section in sections:
        for observation_id in section.get("observation_ids", []):
            if observation_id not in observations:
                found["unknown"].append({"section_id": section["section_id"], "entity_kind": "observation", "id": observation_id})
    for section_id, kind, entity_id, version, role in refs:
        states = findings if kind == "finding" else candidates
        row = states.get(entity_id)
        exists = (
            row is not None
            and conn.execute(
                "SELECT 1 FROM entity_version WHERE investigation_id=? AND kind=? AND entity_id=? AND version=? AND update_no<=?",
                (investigation_id, kind, entity_id, version, update_no),
            ).fetchone()
            is not None
        )
        if not exists or row is None:
            found["unknown"].append({"section_id": section_id, "entity_kind": kind, "id": entity_id, "version": version})
            continue
        replaced = version < row["version"]
        if kind == "candidate" and role == "assert" and not row["withdrawn"] and not replaced:
            cited_candidates.add(entity_id)
        if role == "assert":
            if row["withdrawn"]:
                found["withdrawn_referenced"].append({"section_id": section_id, "entity_kind": kind, "id": entity_id, "version": version})
            elif replaced:
                found["stale"].append(
                    {"section_id": section_id, "entity_kind": kind, "id": entity_id, "version": version, "latest_version": row["version"]}
                )
            elif kind == "finding":
                asserted.setdefault(entity_id, []).append(section_id)
        elif row["withdrawn"] or replaced:
            if kind == "finding":
                noted.add(entity_id)
        else:
            found["note_without_withdrawal"].append({"section_id": section_id, "entity_kind": kind, "id": entity_id, "version": version})
    found["duplicate"] = [
        {"id": entity_id, "section_ids": section_ids} for entity_id, section_ids in sorted(asserted.items()) if len(section_ids) > 1
    ]

    for entity_id, row in findings.items():
        if row["withdrawn"]:
            continue
        if entity_id not in asserted:
            found["missing"].append({"id": entity_id, "version": row["version"]})
        body = json.loads(row["body"])
        if body.get("confidence") == "observed" and not any(
            (observations.get(observation_id) is not None and not observations[observation_id]["withdrawn"])
            for observation_id in body.get("observation_ids", [])
        ):
            found["evidence_missing"].append({"id": entity_id, "version": row["version"]})

    for entity_id, row in candidates.items():
        if row["withdrawn"]:
            continue
        body = json.loads(row["body"])
        if "resolved_by" in body:
            continue
        if entity_id not in cited_candidates:
            found["candidate_missing"].append({"id": entity_id, "version": row["version"]})
        if not body.get("reason"):
            found["one_sided_open"].append({"id": entity_id, "version": row["version"]})

    found["coverage_open"] = [
        {"id": entity_id, "state": "pending"} for entity_id, row in coverage.items() if json.loads(row["body"]).get("state") == "pending"
    ]

    # What changed since the previous report must be in this one; what the user was told must be corrected in it.
    window = conn.execute(
        "SELECT * FROM change WHERE investigation_id=? AND entity_kind='finding' AND update_no>? AND update_no<=? ORDER BY change_no",
        (investigation_id, previous_update, update_no),
    ).fetchall()
    flagged: set[tuple[str, str]] = set()
    for change in window:
        entity_id = change["entity_id"]
        row = findings.get(entity_id)
        if row is None:
            continue
        if change["change_kind"] in _CHANGED and not row["withdrawn"] and entity_id not in asserted and ("latest", entity_id) not in flagged:
            flagged.add(("latest", entity_id))
            found["change_unreferenced"].append(
                {
                    "id": entity_id,
                    "change_kind": change["change_kind"],
                    "update_no": change["update_no"],
                    "reason": "the latest version is not asserted",
                }
            )
        silent_withdrawal = change["change_kind"] == "withdraw" and entity_id not in noted and ("withdrawn", entity_id) not in flagged
        if silent_withdrawal and _told_before(conn, investigation_id, entity_id, change["update_no"]):
            flagged.add(("withdrawn", entity_id))
            found["change_unreferenced"].append(
                {
                    "id": entity_id,
                    "change_kind": "withdraw",
                    "update_no": change["update_no"],
                    "reason": "the user was told of this finding and no section notes its withdrawal",
                }
            )

    if texts is not None:
        found["unresolved_marker"] = _unresolved_markers(conn, investigation_id, sections, texts, observations, update_no)

    not_checked: list[str] = [] if texts is not None else ["unresolved_marker"]
    if text_hashes is None:
        not_checked.insert(0, "undeclared_change")
    elif previous is not None:
        before = _text_hashes(conn, investigation_id, int(previous["report_no"]))
        differing = sorted({section_id for section_id in before.keys() | text_hashes.keys() if before.get(section_id) != text_hashes.get(section_id)})
        declared: set[str] = set()
        for change in conn.execute(
            "SELECT sections FROM change WHERE investigation_id=? AND update_no>? AND update_no<=?", (investigation_id, previous_update, update_no)
        ):
            declared.update(json.loads(change["sections"]))
        found["undeclared_change"] = [
            {"section_id": section_id, "difference": "added" if section_id not in before else "removed" if section_id not in text_hashes else "text"}
            for section_id in differing
            if section_id not in declared
        ]

    later: list[dict[str, Any]] = []
    if saved_report_no is not None:
        for entity_id in sorted(asserted):
            events = conn.execute(
                "SELECT update_no, change_kind, to_version FROM change WHERE investigation_id=? AND entity_kind='finding' AND entity_id=? "
                "AND update_no>? AND update_no<=? AND change_kind<>'unchanged' ORDER BY change_no",
                (investigation_id, entity_id, update_no, later_until if later_until is not None else 2**62),
            ).fetchall()
            if events:
                later.append(
                    {
                        "id": entity_id,
                        "later": [{"update_no": e["update_no"], "change_kind": e["change_kind"], "version": e["to_version"]} for e in events],
                    }
                )
    return {"diagnostics": found, "later_changes": later, "not_checked": not_checked}
