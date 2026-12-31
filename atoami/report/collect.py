# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a report export writes, read from the investigation record and the case's results. Nothing is written and no tool runs."""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.core.adhoc_jobs import read_job, result_jsonl_path
from atoami.mcp.catalog import case_creation_operation_id
from atoami.mcp.errors import ToolFailure
from atoami.mcp.investigation_store import entity_row, latest_report, open_for_read, version_row
from atoami.mcp.row_ref import decode_row_ref
from atoami.mcp.row_value import RefChanged, RefRowMissing, read_row

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class Section:
    section_id: str
    heading: str
    text: str
    #: The observations the section cites, directly or through a finding or candidate, each once, in the order first met.
    observation_ids: list[str]


@dataclass(slots=True)
class Observation:
    observation_id: str
    version: int
    withdrawn: bool
    body: dict[str, Any]
    #: ``(section index, "finding F1 version 2")`` for each version through which a section cites it; ``None`` for a direct citation.
    cited_by: list[tuple[int, str | None]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Report:
    case_id: str
    investigation_id: str
    title: str
    report_no: int
    label: str | None
    saved_at: str
    sections: list[Section]
    #: In the order the sections first cite them.
    observations: list[Observation]


@dataclass(frozen=True, slots=True)
class Row:
    """The row a citation names, or why it cannot be written. Exactly one of the two is set."""

    values: dict[str, Any] | None = None
    reason: str | None = None


def _missing(message: str) -> FileNotFoundError:
    return FileNotFoundError(f"E_INPUT_NOT_FOUND: {message}")


def _failure(failure: ToolFailure) -> ValueError:
    return ValueError(f"{failure.error_object.error_code}: {failure.error_object.message}")


def load_report(cases_dir: Path, case_id: str, investigation_id: str, report_no: int | None) -> Report:
    """The saved report ``report_no`` (the latest when ``None``) with every observation its sections cite."""
    try:
        conn = open_for_read(cases_dir / case_id, case_creation_operation_id(cases_dir, case_id))
    except ToolFailure as failure:
        raise _failure(failure) from failure
    if conn is None:
        msg = f"case {case_id!r} has no investigation record"
        raise _missing(msg)
    with closing(conn):
        found = conn.execute("SELECT title FROM investigation WHERE investigation_id=?", (investigation_id,)).fetchone()
        if found is None:
            msg = f"case {case_id!r} has no investigation {investigation_id!r}"
            raise _missing(msg)
        if report_no is None:
            report = latest_report(conn, investigation_id, 2**63 - 1)
        else:
            report = conn.execute("SELECT * FROM report WHERE investigation_id=? AND report_no=?", (investigation_id, report_no)).fetchone()
        if report is None:
            what = "no saved report" if report_no is None else f"no report {report_no}"
            msg = f"investigation {investigation_id!r} has {what}"
            raise _missing(msg)
        saved = conn.execute(
            "SELECT recorded_at FROM updates WHERE investigation_id=? AND update_no=?", (investigation_id, report["update_no"])
        ).fetchone()
        sections, observations = _sections(conn, investigation_id, report)
        return Report(case_id, investigation_id, found["title"], report["report_no"], report["label"], saved["recorded_at"], sections, observations)


def _sections(conn: sqlite3.Connection, inv: str, report: sqlite3.Row) -> tuple[list[Section], list[Observation]]:
    number, update_no = report["report_no"], report["update_no"]
    observations: dict[str, Observation] = {}
    sections: list[Section] = []
    rows = conn.execute("SELECT * FROM report_section WHERE investigation_id=? AND report_no=? ORDER BY position", (inv, number)).fetchall()
    for index, row in enumerate(rows):
        key = (inv, number, row["section_id"])
        cites: list[tuple[str, str | None]] = [
            (cite["observation_id"], None)
            for cite in conn.execute(
                "SELECT observation_id FROM report_cite WHERE investigation_id=? AND report_no=? AND section_id=? ORDER BY observation_id", key
            )
        ]
        for ref in conn.execute(
            "SELECT * FROM report_ref WHERE investigation_id=? AND report_no=? AND section_id=? ORDER BY entity_kind DESC, entity_id, version", key
        ).fetchall():
            # The version the report names, not the latest one: a ``note`` may cite a replaced or withdrawn version.
            entity = version_row(conn, inv, ref["entity_kind"], ref["entity_id"], ref["version"])
            assert entity is not None  # noqa: S101 -- publish_report refuses a version that does not exist
            through = f"{ref['entity_kind']} {ref['entity_id']} version {ref['version']} ({ref['role']})"
            cites.extend((observation_id, through) for observation_id in json.loads(entity["body"]).get("observation_ids", []))
        ids: list[str] = []
        for observation_id, source in cites:
            observation = observations.get(observation_id)
            if observation is None:
                stored = entity_row(conn, inv, "observation", observation_id, update_no)
                if stored is None:  # a finding may name an observation that was never recorded
                    continue
                observation = observations[observation_id] = Observation(
                    observation_id, stored["version"], bool(stored["withdrawn"]), json.loads(stored["body"])
                )
            if observation_id not in ids:
                ids.append(observation_id)
            if (index, source) not in observation.cited_by:
                observation.cited_by.append((index, source))
        sections.append(Section(row["section_id"], row["heading"], row["text"], ids))
    return sections, list(observations.values())


def cited_row(cases_dir: Path, case_id: str, body: dict[str, Any]) -> Row | None:
    """The row of a ``row`` or ``adhoc_row`` citation; ``None`` for the kinds that name no row. Never another row in its place."""
    locator = body["locator"]
    try:
        if locator["kind"] == "row":
            return _store_row(cases_dir, case_id, locator)
        if locator["kind"] == "adhoc_row":
            return _adhoc_row(cases_dir / case_id, body["arguments"]["operation_id"], locator["row"])
    except ToolFailure as failure:
        return Row(reason=f"the row cannot be read ({failure.error_object.error_code}: {failure.error_object.message})")
    except (OSError, ValueError, KeyError) as exc:
        return Row(reason=f"the row cannot be read ({type(exc).__name__}: {exc})")
    return None


def _store_row(cases_dir: Path, case_id: str, locator: dict[str, Any]) -> Row:
    ref = decode_row_ref(locator["ref"])
    if ref.case_id != case_id:
        return Row(reason="the reference names another case")
    try:
        return Row(values=read_row(cases_dir, ref))
    except RefChanged:
        return Row(reason="the store is being written, or was analyzed again since the row was cited")
    except RefRowMissing:
        return Row(reason="the store holds no such row")


def _adhoc_row(case_dir: Path, operation_id: str, number: int) -> Row:
    path = result_jsonl_path(case_dir, operation_id)
    if read_job(case_dir, operation_id) is None or not path.is_file():
        return Row(reason="the result of the ad-hoc job has been deleted")
    with path.open("rb") as handle:
        for index, line in enumerate(handle):
            if index == number:
                return Row(values={"_row": number, **json.loads(line)})
    return Row(reason="the result holds no such row")
