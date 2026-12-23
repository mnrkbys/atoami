#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Check that CHANGELOG.md is well formed and fits VERSION.

The headings must be ``## [Unreleased]`` followed by ``## [<version>] - <YYYY-MM-DD>``, newest first, each version in the
form ``atoami.version`` accepts. The version in ``VERSION`` must have a section, or ``Unreleased`` must
hold at least one entry (the notes of the version being prepared).

    python scripts/check_changelog.py [--root DIR]
"""

import argparse
import datetime
import re
import sys
from itertools import pairwise
from pathlib import Path

from atoami.version import validate_version_format

HEADING = re.compile(r"^## \[(?P<name>[^\]]+)\](?: - (?P<date>\S+))?$")
#: ``date.fromisoformat`` also takes ``20261230``; release-notes.sh takes only this spelling.
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _scan(changelog: str) -> tuple[list[tuple[str, str | None, int]], bool, list[str]]:
    """The headings (name, date, line), whether ``Unreleased`` has an entry, and the lines that are not headings."""
    headings: list[tuple[str, str | None, int]] = []
    unreleased_entry = False
    malformed: list[str] = []
    current: str | None = None
    for number, line in enumerate(changelog.splitlines(), start=1):
        if line.startswith("## "):
            match = HEADING.match(line)
            if match is None:
                malformed.append(f"line {number}: not a changelog heading: {line!r}")
                current = None
                continue
            headings.append((match["name"], match["date"], number))
            current = match["name"]
        elif current == "Unreleased" and line.strip() and not line.startswith("#"):
            unreleased_entry = True
    return headings, unreleased_entry, malformed


def _heading_problems(headings: list[tuple[str, str | None, int]]) -> tuple[list[str], list[str]]:
    """The problems of the headings, and the versions they name."""
    found: list[str] = []
    versions: list[str] = []
    dates: list[datetime.date] = []
    for name, date, number in headings:
        if name == "Unreleased":
            if date is not None:
                found.append(f"line {number}: the Unreleased section has no date")
            continue
        try:
            validate_version_format(name, source=f"CHANGELOG.md line {number}")
        except ValueError:
            found.append(f"line {number}: '{name}' is not a product version")
        if name in versions:
            found.append(f"line {number}: the section {name} appears twice")
        versions.append(name)
        try:
            if date is None or DATE.fullmatch(date) is None:
                raise ValueError(date)  # noqa: TRY301 -- one handler for both kinds of bad date
            dates.append(datetime.date.fromisoformat(date))
        except ValueError:
            found.append(f"line {number}: the section {name} needs a date, '## [{name}] - YYYY-MM-DD'")
    if any(later > earlier for earlier, later in pairwise(dates)):
        found.append("the sections are not newest first")
    return found, versions


def problems(changelog: str, version: str) -> list[str]:
    """What is wrong with ``changelog`` for the product version ``version``; empty when nothing is."""
    headings, unreleased_entry, found = _scan(changelog)
    if not headings or headings[0][0] != "Unreleased":
        found.append("the first section must be '## [Unreleased]'")
    heading_problems, versions = _heading_problems(headings)
    found.extend(heading_problems)
    if version not in versions and not unreleased_entry:
        found.append(f"VERSION {version} has no section, and Unreleased has no entry for it")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="repository root (default: this repository)")
    args = parser.parse_args(argv)
    version = (args.root / "VERSION").read_text(encoding="utf-8").strip()
    found = problems((args.root / "CHANGELOG.md").read_text(encoding="utf-8"), version)
    for message in found:
        print(f"CHANGELOG.md: {message}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
