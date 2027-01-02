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
from atoami.mcp.investigation_store import entity_row, latest_report, open_for_read, report_rows, version_row
from atoami.mcp.row_ref import decode_row_ref
from atoami.mcp.row_value import RefChanged, RefRowMissing, read_row

if TYPE_CHECKING:
    import sqlite3
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class Observation:
    observation_id: str
    version: int
    withdrawn: bool
    body: dict[str, Any]


@dataclass(slots=True)
class Judgment:
    """A finding or candidate version the report names."""

    kind: str
    entity_id: str
    version: int
    #: ``assert`` (a current judgment when the report was saved) or ``note`` (a replaced or withdrawn version).
    role: str
    body: dict[str, Any]
    #: The observations the version rests on, in time order; those without a time come last.
    observation_ids: list[str]
    #: The indexes of the sections that cite it.
    sections: list[int] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Section:
    heading: str
    text: str
    #: The findings and candidates the section cites.
    judgments: list[Judgment]
    #: The observations the section cites itself.
    observation_ids: list[str]
    #: The rows its text names: ``mark``, ``ref`` and ``where`` each (ADR-0318).
    rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Report:
    case_id: str
    investigation_id: str
    title: str
    report_no: int
    label: str | None
    saved_at: str
    sections: list[Section]
    #: Findings before candidates, in the order the sections first cite them.
    judgments: list[Judgment]
    observations: dict[str, Observation]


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
        sections, judgments, observations = _sections(conn, investigation_id, report)
        return Report(
            case_id, investigation_id, found["title"], report["report_no"], report["label"], saved["recorded_at"], sections, judgments, observations
        )


def _sections(conn: sqlite3.Connection, inv: str, report: sqlite3.Row) -> tuple[list[Section], list[Judgment], dict[str, Observation]]:
    number, update_no = report["report_no"], report["update_no"]
    observations: dict[str, Observation] = {}
    judgments: dict[tuple[str, str, int], Judgment] = {}
    sections: list[Section] = []

    def recorded(ids: list[str]) -> list[str]:
        """``ids`` without repeats and without those no observation was recorded for, each loaded as of the report."""
        kept = []
        for observation_id in dict.fromkeys(ids):
            if observation_id not in observations:
                stored = entity_row(conn, inv, "observation", observation_id, update_no)
                if stored is None:  # a finding may name an observation that was never recorded
                    continue
                observations[observation_id] = Observation(observation_id, stored["version"], bool(stored["withdrawn"]), json.loads(stored["body"]))
            kept.append(observation_id)
        return kept

    def by_time(observation_id: str) -> tuple[bool, str, str]:
        utc = observations[observation_id].body["utc"]
        return utc is None, utc or "", observation_id

    rows = conn.execute("SELECT * FROM report_section WHERE investigation_id=? AND report_no=? ORDER BY position", (inv, number)).fetchall()
    named = report_rows(conn, inv, number)
    for index, row in enumerate(rows):
        key = (inv, number, row["section_id"])
        cited: list[Judgment] = []
        for ref in conn.execute(
            "SELECT * FROM report_ref WHERE investigation_id=? AND report_no=? AND section_id=? ORDER BY entity_kind DESC, entity_id, version", key
        ).fetchall():
            identity = (ref["entity_kind"], ref["entity_id"], ref["version"])
            judgment = judgments.get(identity)
            if judgment is None:
                # The version the report names, not the latest one: a ``note`` may cite a replaced or withdrawn version.
                entity = version_row(conn, inv, *identity)
                assert entity is not None  # noqa: S101 -- publish_report refuses a version that does not exist
                body = json.loads(entity["body"])
                ids = sorted(recorded(body.get("observation_ids", [])), key=by_time)
                judgment = judgments[identity] = Judgment(*identity, ref["role"], body, ids)
            if index not in judgment.sections:
                judgment.sections.append(index)
                cited.append(judgment)
        direct = [
            cite["observation_id"]
            for cite in conn.execute(
                "SELECT observation_id FROM report_cite WHERE investigation_id=? AND report_no=? AND section_id=? ORDER BY observation_id", key
            )
        ]
        sections.append(Section(row["heading"], row["text"], cited, sorted(recorded(direct), key=by_time), named.get(row["section_id"], [])))
    ordered = sorted(judgments.values(), key=lambda judgment: judgment.kind != "finding")  # stable: the citing order within a kind
    return sections, ordered, observations


def cited_row(cases_dir: Path, case_id: str, body: dict[str, Any]) -> Row | None:
    """The row of a ``row`` or ``adhoc_row`` citation; ``None`` for the kinds that name no row. Never another row in its place."""
    locator = body["locator"]
    try:
        if locator["kind"] == "row":
            return named_row(cases_dir, case_id, locator["ref"])
        if locator["kind"] == "adhoc_row":
            return _adhoc_row(cases_dir / case_id, body["arguments"]["operation_id"], locator["row"])
    except ToolFailure as failure:
        return Row(reason=f"the row cannot be read ({failure.error_object.error_code}: {failure.error_object.message})")
    except (OSError, ValueError, KeyError) as exc:
        return Row(reason=f"the row cannot be read ({type(exc).__name__}: {exc})")
    return None


def named_row(cases_dir: Path, case_id: str, ref_text: str) -> Row:
    """The row a ``_ref`` names, or why it cannot be written."""
    try:
        return _store_row(cases_dir, case_id, ref_text)
    except ToolFailure as failure:
        return Row(reason=f"the row cannot be read ({failure.error_object.error_code}: {failure.error_object.message})")
    except (OSError, ValueError, KeyError) as exc:
        return Row(reason=f"the row cannot be read ({type(exc).__name__}: {exc})")


def _store_row(cases_dir: Path, case_id: str, ref_text: str) -> Row:
    ref = decode_row_ref(ref_text)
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
