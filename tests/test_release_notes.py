# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, S603, S607
"""The release notes script (``.github/scripts/release-notes.sh``)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_check_changelog import GOOD, checker

NOTES_SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "release-notes.sh"

# On Windows ``bash`` is WSL's, which does not take Windows paths; the script runs in the release job, on Linux.
needs_bash = pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None or shutil.which("git") is None, reason="needs bash and git")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@example.test", "-c", "user.name=t", *args], cwd=root, check=True, capture_output=True)


def _notes(root: Path, tag: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(NOTES_SCRIPT), tag, "owner/repo", str(root / "CHANGELOG.md")], cwd=root, capture_output=True, text=True, check=False
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "CHANGELOG.md").write_text(GOOD, encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "CHANGELOG.md")
    _git(tmp_path, "commit", "-q", "-m", "first")
    _git(tmp_path, "tag", "v2026.12.0a1")
    (tmp_path / "other.txt").write_text("x", encoding="utf-8")
    _git(tmp_path, "add", "other.txt")
    _git(tmp_path, "commit", "-q", "-m", "second")
    _git(tmp_path, "tag", "v2026.12.1")
    return tmp_path


@needs_bash
def test_the_notes_of_the_first_release_are_its_section_without_a_comparison(repo: Path) -> None:
    result = _notes(repo, "v2026.12.0a1")
    assert result.returncode == 0
    assert result.stdout == "### Added\n\n- Another thing.\n"


@needs_bash
def test_the_notes_of_a_later_release_link_the_comparison_with_the_previous_tag(repo: Path) -> None:
    result = _notes(repo, "v2026.12.1")
    assert result.returncode == 0
    assert result.stdout == ("### Fixed\n\n- A thing.\n\n**Full Changelog**: https://github.com/owner/repo/compare/v2026.12.0a1...v2026.12.1\n")


@needs_bash
@pytest.mark.parametrize(
    ("tag", "message"),
    [("v2027.1.0", "no section for 2027.1.0"), ("v2026.12", "no section for 2026.12"), ("v2026.12.0", "no section for 2026.12.0")],
)
def test_a_tag_without_a_section_fails(repo: Path, tag: str, message: str) -> None:
    result = _notes(repo, tag)
    assert result.returncode == 1
    assert message in result.stderr
    assert result.stdout == ""


@needs_bash
def test_a_section_without_a_date_or_without_text_fails(repo: Path) -> None:
    text = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    (repo / "CHANGELOG.md").write_text(text.replace("[2026.12.1] - 2026-12-30", "[2026.12.1]"), encoding="utf-8")
    assert "has no release date" in _notes(repo, "v2026.12.1").stderr
    (repo / "CHANGELOG.md").write_text(text.replace("### Fixed\n\n- A thing.\n\n", ""), encoding="utf-8")
    assert "is empty" in _notes(repo, "v2026.12.1").stderr


@needs_bash
def test_the_comparison_skips_tags_that_are_not_releases(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(GOOD, encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "CHANGELOG.md")
    _git(tmp_path, "commit", "-q", "-m", "first")
    _git(tmp_path, "tag", "v2026.12.0a1")
    for index, name in enumerate(["checkpoint", "v2026.bad", "v2026.12.0-notes", "v2026.12.01", "v2026.13.0"]):
        (tmp_path / f"x{index}.txt").write_text("x", encoding="utf-8")
        _git(tmp_path, "add", f"x{index}.txt")
        _git(tmp_path, "commit", "-q", "-m", name)
        _git(tmp_path, "tag", name)
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "release")
    _git(tmp_path, "tag", "v2026.12.1")

    result = _notes(tmp_path, "v2026.12.1")

    assert result.returncode == 0
    assert result.stdout.endswith("compare/v2026.12.0a1...v2026.12.1\n")


@needs_bash
@pytest.mark.parametrize("date", ["20261230", "2026-12-3", "2026-13-30", "2026-02-30", "2027-02-29", "2026-12-00", "0000-00-00", "0000-01-01"])
def test_both_checks_reject_a_date_that_is_not_a_real_yyyy_mm_dd(repo: Path, date: str) -> None:
    text = GOOD.replace("2026-12-30", date)
    (repo / "CHANGELOG.md").write_text(text, encoding="utf-8")
    assert "has no release date" in _notes(repo, "v2026.12.1").stderr
    assert any("needs a date" in problem for problem in checker.problems(text, "2026.12.1"))


@needs_bash
@pytest.mark.parametrize("date", ["2028-02-29", "2026-12-31", "2000-02-29"])
def test_both_checks_accept_a_real_date(repo: Path, date: str) -> None:
    text = GOOD.replace("2026-12-30", date)
    (repo / "CHANGELOG.md").write_text(text, encoding="utf-8")
    assert _notes(repo, "v2026.12.1").returncode == 0
    assert not any("date" in problem for problem in checker.problems(text, "2026.12.1"))


@needs_bash
def test_both_checks_reject_trailing_space_after_the_date(repo: Path) -> None:
    text = GOOD.replace("2026-12-30", "2026-12-30  ")
    (repo / "CHANGELOG.md").write_text(text, encoding="utf-8")
    assert "has no release date" in _notes(repo, "v2026.12.1").stderr
    assert checker.problems(text, "2026.12.1") != []


@needs_bash
def test_the_comparison_looks_through_any_number_of_tags_that_are_not_releases(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(GOOD, encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "CHANGELOG.md")
    _git(tmp_path, "commit", "-q", "-m", "first")
    _git(tmp_path, "tag", "v2026.12.0a1")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "checkpoints")
    for index in range(120):
        _git(tmp_path, "tag", f"v2026.checkpoint{index}")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "release")
    _git(tmp_path, "tag", "v2026.12.1")

    result = _notes(tmp_path, "v2026.12.1")

    assert result.returncode == 0
    assert result.stdout.endswith("compare/v2026.12.0a1...v2026.12.1\n")
