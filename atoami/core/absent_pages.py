# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The one rule for the runs of absent pages of a dumped file, kept by the worker that writes them and checked by the reader that lists them.

A file's pages are its 4096-byte pages counted from its start, a short last page counted too (the way ``zero_pages`` counts). The runs are
``{"offset": <byte offset, a multiple of 4096>, "pages": <count>}`` in file order, merged, at most :data:`MAX_RANGES`, and with the
count of the runs left out they account for ``absent_pages`` (docs/mcp/06-evidence-access.md, ADR-0217).
"""

from __future__ import annotations

from typing import Any

PAGE_SIZE = 4096
MAX_RANGES = 64


def is_count(value: object) -> bool:
    """A non-negative integer that is not a boolean."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def ranges_problem(absent_pages: int, ranges: object, omitted: int, pages: int) -> str | None:
    """What is wrong with the runs of a file of ``pages`` pages that has ``absent_pages`` absent, or ``None`` when they fit.

    The count is within the file's pages, each run has the documented shape, lies in the file, and follows the one before it with a
    page between (ordered, aligned, neither overlapping nor adjacent), there are at most 64, and they add up to ``absent_pages`` --
    or to less than it by at least ``omitted`` runs when some are left out.
    """
    if not isinstance(ranges, list) or len(ranges) > MAX_RANGES or absent_pages > pages:
        return "has runs or a count outside the file"
    listed = 0
    next_free = 0
    for run in ranges:
        if not isinstance(run, dict) or set(run) != {"offset", "pages"} or not all(is_count(run[key]) for key in run):
            return "has a run of another shape"
        first, count = run["offset"] // PAGE_SIZE, run["pages"]
        if run["offset"] % PAGE_SIZE or count < 1 or first < next_free or first + count > pages or (listed and first == next_free):
            return "has runs that are not ordered, aligned and inside the file"
        listed += count
        next_free = first + count
    if (omitted == 0 and listed != absent_pages) or (omitted > 0 and absent_pages - listed < omitted):
        return "has runs that do not add up to its absent pages"
    return None


def entry_fits(entry: dict[str, Any], size: int) -> bool:
    """Whether a manifest entry ``{pages, ranges, ranges_omitted}`` fits a file of ``size`` bytes."""
    pages = -(-size // PAGE_SIZE)
    return (
        is_count(entry.get("pages"))
        and is_count(entry.get("ranges_omitted"))
        and ranges_problem(entry["pages"], entry.get("ranges"), entry["ranges_omitted"], pages) is None
    )
