# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Narrowing texts down with ripgrep, and collecting what each value hit (docs/mcp/06-evidence-access.md「走査」)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import raise_if_canceled
from atoami.indicators.matching import Matcher, original_span
from atoami.runners.tool_exec import run_tool

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.indicators.values import Indicator

MAX_MATCH_COUNT = 10_000
MAX_SAMPLES = 5
EXCERPT_MARGIN = 200
#: The characters of the strings put into one input of ripgrep.
BATCH_CHARACTERS = 8 * 1024**2
_REGEX_SIZE_LIMIT = "1G"
_CONTROL_TO_UNIT_SEPARATOR = str.maketrans("\0\r\n", "\x1f\x1f\x1f")

TIMEOUT = "E_ADHOC_TIMEOUT"


class SearchTimeout(RuntimeError):  # noqa: N818 -- the deadline of the job, not a fault of a source
    """The job's time is up."""


class ScanFailed(Exception):  # noqa: N818 -- what one source ends as, not a failure of the job
    """ripgrep did not answer for a source, so nothing may be said of it."""


class Scanner:
    """The values of a search, ripgrep, and the deadline: what every source is read with."""

    def __init__(self, rg: Path, indicators: list[Indicator], workdir: Path, *, deadline: float, max_pattern: int) -> None:
        """``deadline`` is a reading of :func:`time.monotonic`; ``max_pattern`` is the longest pattern ``search_strings`` takes."""
        self.rg = rg
        self.max_pattern = max_pattern
        self.indicators = indicators
        self.matcher = Matcher(indicators)
        self.workdir = workdir
        self.deadline = deadline
        workdir.mkdir(parents=True, exist_ok=True)
        self._fixed = workdir / "fixed.txt"
        self._expressions = workdir / "expressions.txt"
        self._input = workdir / "input.txt"
        self._skipped: frozenset[int] | None = None
        self._expressions.write_text("".join(f"{expression}\n" for expression in self.matcher.expressions), encoding="utf-8")

    def check(self) -> None:
        raise_if_canceled("searching for indicators")
        if time.monotonic() >= self.deadline:
            msg = f"{TIMEOUT}: the search did not finish in time"
            raise SearchTimeout(msg)

    def _fixed_without(self, skip: frozenset[int]) -> bool:
        """Write the literals to search without the values of ``skip``; ``False`` when none is left."""
        if skip != self._skipped:
            literals = self.matcher.literals_without(skip)
            self._fixed.write_text("".join(f"{literal}\n" for literal in literals), encoding="utf-8")
            self._skipped, self._any_fixed = skip, bool(literals)
        return self._any_fixed

    def candidates(self, path: Path, *, ignore_case: bool = False, skip: frozenset[int] = frozenset()) -> list[int]:
        """The numbers (from 1) of the lines of ``path`` that may hold a value, ascending."""
        found: set[int] = set()
        passes = []
        if self._fixed_without(skip):
            passes.append(["-F", "-f", str(self._fixed)])
        if self.matcher.expressions:
            passes.append([f"--regex-size-limit={_REGEX_SIZE_LIMIT}", f"--dfa-size-limit={_REGEX_SIZE_LIMIT}", "-f", str(self._expressions)])
        for arguments in passes:
            self.check()
            command = [str(self.rg), "--no-config", "--text", "--line-number", "--no-filename", "--no-heading", "--color=never"]
            command += ["--max-columns=1", "--encoding=none", *(["-i"] if ignore_case else []), *arguments, "--", str(path)]
            try:
                completed = run_tool(command, tool_name="rg", timeout_seconds=max(self.deadline - time.monotonic(), 1.0), accepted_exit_codes=(0, 1))
            except RuntimeError as exc:
                self.check()  # a cancellation or the deadline is the job's end, not the source's
                raise ScanFailed(str(exc)) from exc
            for line in completed.stdout.split("\n"):
                number, separator, _ = line.partition(":")
                if separator:
                    found.add(int(number))
        return sorted(found)

    def candidates_in(self, data: bytes, *, ignore_case: bool = False, skip: frozenset[int] = frozenset()) -> list[int]:
        """:meth:`candidates` of the lines of ``data``."""
        self._input.write_bytes(data)
        return self.candidates(self._input, ignore_case=ignore_case, skip=skip)

    def find(self, text: str, skip: frozenset[int] = frozenset()) -> dict[int, tuple[int, int]]:
        """``value index -> span in text`` of the values ``text`` holds, decided on its casefolded form; none of ``skip``."""
        folded = text.casefold()
        return {index: original_span(text, *span) for index, span in self.matcher.find(folded, skip).items()}

    def scan_strings(self, strings: list[str]) -> dict[int, dict[int, tuple[int, int]]]:
        """``position in strings -> (value index -> span)`` for the strings that hold a value."""
        if not strings:
            return {}
        lines = "\n".join(text.casefold().translate(_CONTROL_TO_UNIT_SEPARATOR) for text in strings) + "\n"
        found = {}
        for number in self.candidates_in(lines.encode("utf-8", errors="replace")):
            hits = self.find(strings[number - 1])
            if hits:
                found[number - 1] = hits
        return found


def full(hits: dict[int, Tally]) -> frozenset[int]:
    """The values a source need not be searched for any further, their counts marked as stopped."""
    reached = frozenset(index for index, tally in hits.items() if tally.count >= MAX_MATCH_COUNT)
    for index in reached:
        hits[index].capped = True
    return reached


def excerpt(text: str, start: int, end: int) -> str:
    return text[max(0, start - EXCERPT_MARGIN) : end + EXCERPT_MARGIN]


@dataclass(slots=True)
class Tally:
    """What one value hit in one source."""

    count: int = 0
    capped: bool = False
    samples: list[dict[str, Any]] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    #: The call that leads back to the rows, once one has been confirmed.
    query: dict[str, Any] | None = None

    def add_unit(self) -> bool:
        """Count one more row or line; ``False`` once the count stopped."""
        if self.count >= MAX_MATCH_COUNT:
            self.capped = True
            return False
        self.count += 1
        return True
