# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What of the case is no longer as a finished search read it (docs/mcp/06「結果の古さ」). No file's content is read."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.indicators.plan import ANALYSIS_RUNNING, INTEGRITY_MISMATCH, build_plan, observe
from atoami.indicators.sources import CHANGED

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.indicators.sources import Unit

W_ADHOC_SEARCH_STALE = "W_ADHOC_SEARCH_STALE"
_KINDS = ("added", "changed", "removed", "now_available")
_NAMED = 20
#: A source that was looked at and not read for one of these may be readable now; the others are what the source is.
_TRANSIENT = frozenset({CHANGED, ANALYSIS_RUNNING})


def _key(source: dict[str, Any]) -> tuple[Any, ...]:
    # Of the offset spaces only the compression store is a source of its own; that a file is decompressed is learnt by reading it.
    named = tuple(source.get(name) for name in ("host_id", "artifact_id", "kind", "capability", "path"))
    return (*named, source.get("offset_space") == "compressed_store")


def _skipped_reason(skipped: list[list[Any]], source: dict[str, Any]) -> str | None:
    """Why the search did not plan a source it has no record of, or ``None`` when nothing it skipped covers it."""
    for host_id, artifact_id, reason, name in skipped:
        if (host_id, artifact_id) == (source["host_id"], source["artifact_id"]) and name in {None, source.get("path"), source.get("capability")}:
            return str(reason)
    return None


def _recorded_change(case_dir: Path, record: dict[str, Any], unit: Unit | None, busy: set[tuple[str, str | None, str | None]]) -> str | None:
    """What became of a source the search recorded: ``changed``, ``removed``, ``now_available`` or nothing."""
    source = record["source"]
    if not record.get("read"):
        return "now_available" if unit is not None and record.get("reason") in _TRANSIENT else None
    if unit is None:
        being_written = (source["host_id"], source["artifact_id"], source.get("capability")) in busy
        return "changed" if being_written else "removed"
    return "changed" if observe(case_dir, unit) != record["observation"] else None


def stale_sources(case_dir: Path, job: dict[str, Any]) -> dict[str, Any] | None:
    """``added`` / ``changed`` / ``removed`` / ``now_available`` since ``job`` ran, or ``None`` when nothing is."""
    plan = build_plan(case_dir, expected=job.get("expected", []), skips_extraction=False, check=lambda: None, verify=False)
    current = {_key(unit.source.to_json()): unit for unit in plan.units}
    busy = {(skip.host_id, skip.artifact_id, skip.name) for skip in plan.skipped if skip.reason == ANALYSIS_RUNNING}
    found: dict[str, list[dict[str, Any]]] = {kind: [] for kind in _KINDS}
    recorded = set()
    for record in job.get("sources", []):
        source = record["source"]
        recorded.add(_key(source))
        kind = _recorded_change(case_dir, record, current.get(_key(source)), busy)
        if kind is not None:
            found[kind].append(source)
    skipped = job.get("skipped", [])
    for key, unit in current.items():
        if key in recorded:
            continue
        source = unit.source.to_json()
        reason = _skipped_reason(skipped, source)
        if reason is None:
            found["added"].append(source)
        elif reason != INTEGRITY_MISMATCH:  # whether the file matches again takes reading it
            found["now_available"].append(source)
    if not any(found.values()):
        return None
    return {kind: {"count": len(sources), "sources": sources[:_NAMED]} for kind, sources in found.items()}
