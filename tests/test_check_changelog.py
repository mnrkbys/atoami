# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, S603, S607
"""The changelog check (``scripts/check_changelog.py``)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("check_changelog", ROOT / "scripts" / "check_changelog.py")
assert _spec is not None
assert _spec.loader is not None
checker = importlib.util.module_from_spec(_spec)
sys.modules["check_changelog"] = checker
_spec.loader.exec_module(checker)

GOOD = """# Changelog

Intro.

## [Unreleased]

## [2026.12.1] - 2026-12-30

### Fixed

- A thing.

## [2026.12.0a1] - 2026-12-23

### Added

- Another thing.
"""


def test_a_well_formed_changelog_has_no_problem() -> None:
    assert checker.problems(GOOD, "2026.12.1") == []
    assert checker.problems(GOOD, "2026.12.0a1") == []


def test_a_version_without_a_section_needs_an_unreleased_entry() -> None:
    assert checker.problems(GOOD, "2027.1.0") == ["VERSION 2027.1.0 has no section, and Unreleased has no entry for it"]
    pending = GOOD.replace("## [Unreleased]\n", "## [Unreleased]\n\n### Added\n\n- Pending.\n", 1)
    assert checker.problems(pending, "2027.1.0") == []


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (GOOD.replace("## [Unreleased]\n\n", ""), "the first section must be '## [Unreleased]'"),
        (GOOD.replace("[2026.12.1] - 2026-12-30", "[2026.12.1]"), "needs a date"),
        (GOOD.replace("2026-12-30", "2026-13-30"), "needs a date"),
        (GOOD.replace("[2026.12.1]", "[2026.12.01]"), "is not a product version"),
        (GOOD.replace("[2026.12.1]", "[2026.12.0a1]"), "appears twice"),
        (GOOD.replace("## [2026.12.0a1] - 2026-12-23", "## [2026.12.0a1] - 2027-01-02"), "not newest first"),
        (GOOD.replace("## [Unreleased]", "## Unreleased"), "not a changelog heading"),
        (GOOD.replace("## [Unreleased]", "## [Unreleased] - 2026-12-24"), "has no date"),
    ],
)
def test_a_malformed_changelog_is_reported(text: str, message: str) -> None:
    assert any(message in problem for problem in checker.problems(text, "2026.12.1"))


def test_this_repository_changelog_fits_its_version() -> None:
    assert checker.main(["--root", str(ROOT)]) == 0
