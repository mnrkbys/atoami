# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The rows of a search's result: every value, then the sources, then the matches (docs/mcp/06「値ごとの状態」「結果」)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.indicators.plan import NOT_PARTIAL
from atoami.indicators.scan import MAX_MATCH_COUNT

if TYPE_CHECKING:
    from atoami.indicators.plan import Skipped
    from atoami.indicators.sources import Scanned, Source
    from atoami.indicators.values import Indicator

MAX_MATCH_ROWS_PER_VALUE = 500
MAX_MATCH_ROWS = 50_000
_NAMES = 5
_HOSTS_NAMED = 20

COLUMNS: list[dict[str, str]] = [
    {"name": name, "type": kind}
    for name, kind in (
        ("row_type", "text"),
        ("value", "text"),
        ("value_type", "text"),
        ("inputs", "json"),
        ("inputs_total", "integer"),
        ("matching", "text"),
        ("status", "text"),
        ("complete", "boolean"),
        ("notes", "json"),
        ("match_count", "integer"),
        ("count_capped", "boolean"),
        ("sources_omitted", "integer"),
        ("host_id", "text"),
        ("artifact_id", "text"),
        ("capability", "text"),
        ("path", "text"),
        ("offset_space", "text"),
        ("columns", "json"),
        ("samples", "json"),
        ("query", "json"),
        ("reason", "text"),
        ("count", "integer"),
        ("names", "json"),
    )
]
_NAMES_OF_COLUMNS = [column["name"] for column in COLUMNS]

_ASCII_NOTE = "not_in_extracted_strings"
_SHA1_NOTE = "sha1_prefix_only"
COVERAGE_NOTES = [
    "memory and unallocated strings are ASCII only and broken into pieces, so no match in them is weak evidence",
]


def _row(**values: Any) -> dict[str, Any]:  # noqa: ANN401 -- the columns of a row
    return {name: values.get(name) for name in _NAMES_OF_COLUMNS}


@dataclass(slots=True)
class Result:
    rows: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    #: Match rows were left out.
    truncated: bool = False


def _source_rows(scanned: list[Scanned], skipped: list[Skipped]) -> tuple[list[dict[str, Any]], int, int]:
    """One row per artifact for what was read, and one per reason for what was not."""
    groups: dict[tuple[str, str, str], list[str | None]] = {}
    searched = not_searched = 0
    for item in scanned:
        source = item.source
        if item.reason is None:
            searched += 1
        else:
            not_searched += 1
        groups.setdefault((source.host_id, source.artifact_id, item.reason or ""), []).append(source.name)
    for skip in skipped:
        not_searched += 1
        groups.setdefault((skip.host_id, skip.artifact_id or "", skip.reason), []).append(skip.name)
    rows = []
    for (host_id, artifact_id, reason), names in sorted(groups.items()):
        named = sorted(name for name in names if name is not None)
        rows.append(
            _row(
                row_type="source",
                status="not_searched" if reason else "searched",
                host_id=host_id,
                artifact_id=artifact_id or None,
                reason=reason or None,
                count=len(named) if named else None,
                names=named[:_NAMES] if named else None,
            )
        )
    return rows, searched, not_searched


def _notes(indicator: Indicator, spellings: list[str]) -> list[str]:
    notes = []
    if not any(spelling.isascii() for spelling in spellings):
        notes.append(_ASCII_NOTE)
    if indicator.type == "hash" and len(indicator.value) == 40:  # noqa: PLR2004 -- SHA-1
        notes.append(_SHA1_NOTE)
    return notes


def _source_order(source: Source) -> tuple[str, str, str, str]:
    return (source.host_id, source.artifact_id, source.name, source.offset_space or "")


def _allotted(wanted: list[int]) -> list[int]:
    """How many match rows each value gets of :data:`MAX_MATCH_ROWS`: one each in turn until the rows or the wants run out."""
    if sum(wanted) <= MAX_MATCH_ROWS:
        return wanted
    given = [0] * len(wanted)
    left = MAX_MATCH_ROWS
    round_number = 0
    while left:
        round_number += 1
        for index, want in enumerate(wanted):
            if left and want >= round_number:
                given[index] += 1
                left -= 1
    return given


def assemble(indicators: list[Indicator], spellings: list[list[str]], scanned: list[Scanned], skipped: list[Skipped], hosts: list[str]) -> Result:
    """The result of the sources ``scanned`` and ``skipped``; ``spellings`` are the forms each value was searched in."""
    partial = any(item.reason is not None and item.reason not in NOT_PARTIAL for item in scanned) or any(
        skip.reason not in NOT_PARTIAL for skip in skipped
    )
    searched_rows = sum(item.rows for item in scanned)
    hashes: dict[int, int] = {}
    for item in scanned:
        for length, count in item.hashes.items():
            hashes[length] = hashes.get(length, 0) + count

    matches: list[list[tuple[Source, dict[str, Any]]]] = [[] for _ in indicators]
    totals = [0] * len(indicators)
    capped = [False] * len(indicators)
    for item in sorted(scanned, key=lambda item: _source_order(item.source)):
        for index, tally in sorted(item.hits.items()):
            totals[index] += tally.count
            capped[index] = capped[index] or tally.capped
            source = item.source
            matches[index].append(
                (
                    source,
                    _row(
                        row_type="match",
                        value=indicators[index].value,
                        value_type=indicators[index].type,
                        match_count=tally.count,
                        count_capped=tally.capped,
                        host_id=source.host_id,
                        artifact_id=source.artifact_id,
                        capability=source.capability,
                        path=source.path,
                        offset_space=source.offset_space,
                        columns=tally.columns or None,
                        samples=tally.samples,
                        query=tally.query,
                    ),
                )
            )

    given = _allotted([min(len(found), MAX_MATCH_ROWS_PER_VALUE) for found in matches])
    value_rows = []
    for index, indicator in enumerate(indicators):
        if totals[index]:
            status = "found"
        elif partial:
            status = "partial"
        elif not searched_rows or (indicator.type == "hash" and not hashes.get(len(indicator.value))):
            status = "not_searchable"
        else:
            status = "not_found"
        value_rows.append(
            _row(
                row_type="value",
                value=indicator.value,
                value_type=indicator.type,
                inputs=indicator.inputs,
                inputs_total=indicator.inputs_total,
                matching=indicator.matching,
                status=status,
                complete=not partial,
                notes=_notes(indicator, spellings[index]),
                match_count=totals[index],
                count_capped=capped[index],
                sources_omitted=len(matches[index]) - given[index],
            )
        )
    source_rows, searched, not_searched = _source_rows(scanned, skipped)
    # An archive or a binary was opened to tell what it is, which is not a source that was searched.
    read_hosts = {item.source.host_id for item in scanned if item.read and item.reason not in NOT_PARTIAL}
    unread = [host for host in hosts if host not in read_hosts]
    coverage = {
        "complete": not partial,
        "hosts": len(hosts),
        "hosts_without_sources": len(unread),
        "hosts_without_sources_ids": unread[:_HOSTS_NAMED],
        "sources_searched": searched,
        "sources_not_searched": not_searched,
        "hash_sources": {"md5": hashes.get(32, 0), "sha1": hashes.get(40, 0), "sha256": hashes.get(64, 0)},
        "match_count_limit": MAX_MATCH_COUNT,
        "notes": COVERAGE_NOTES,
    }
    match_rows = [row for index, found in enumerate(matches) for _, row in found[: given[index]]]
    truncated = any(given[index] < len(found) for index, found in enumerate(matches))
    return Result([*value_rows, *source_rows, *match_rows], coverage, truncated)
