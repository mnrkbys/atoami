# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, S603, S607
"""The scan for strings that must not be published (``scripts/check_public_strings.py``)."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_public_strings.py"

_spec = importlib.util.spec_from_file_location("check_public_strings", SCRIPT)
assert _spec is not None
assert _spec.loader is not None
checker = importlib.util.module_from_spec(_spec)
sys.modules["check_public_strings"] = checker
_spec.loader.exec_module(checker)

ELLIPSIS = "\u2026"
EMPTY = checker.Allowlist()
# A made-up private rule, as the maintainer's private file would hold: the repository names no real identifier.
PRIVATE = checker.Allowlist(denied=(("internal-host", re.compile(r"corp-gateway\.example|\bsecret-project\b", re.IGNORECASE)),))


def rules(text: str, allowlist: checker.Allowlist = EMPTY, path: str = "docs/x.md") -> list[str]:
    return [finding.rule for finding in checker.scan_text(path, text, allowlist)]


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("/home/carol/src", "home-directory"),
        ("/mnt/c/Users/carol/Documents", "wsl-profile"),
        ("/Users/carol/Library", "macos-profile"),
        ("C:\\Users\\carol\\Documents", "windows-profile"),
        ("C:\\\\Users\\\\carol\\\\Documents", "windows-profile"),
    ],
)
def test_the_home_directory_of_a_real_user_is_found(text: str, rule: str) -> None:
    assert rules(text) == [rule]


@pytest.mark.parametrize(
    "text",
    [
        "/home/<user>/src",
        "C:\\Users\\<analyst>\\Desktop",
        f"C:\\Users\\{ELLIPSIS}\\NTUSER.DAT",
        "/home/{user}/x",
        "/Users/$USER/x",
        "https://example.org/Users/",  # a URL path is not a macOS profile
        "ordinary text with no path",
    ],
)
def test_a_placeholder_or_ordinary_text_is_not_found(text: str) -> None:
    assert rules(text) == []


def test_a_private_rule_finds_what_the_repository_does_not_name() -> None:
    assert rules("see corp-gateway.example for it", PRIVATE) == ["internal-host"]
    assert rules("the Secret-Project plan", PRIVATE) == ["internal-host"]
    assert rules("see corp-gateway.example for it") == []


def test_a_name_in_the_allowlist_is_allowed_everywhere_or_only_where_the_glob_says() -> None:
    allowlist = checker.Allowlist((("alice", "*"), ("bob", "tests/*")), ())
    assert rules("C:\\Users\\Alice\\Desktop", allowlist) == []
    assert rules("/home/bob/x", allowlist, path="tests/test_x.py") == []
    assert rules("/home/bob/x", allowlist, path="docs/x.md") == ["home-directory"]
    assert rules("/home/carol/x", allowlist) == ["home-directory"]


def test_a_literal_is_allowed_only_in_the_files_its_glob_names() -> None:
    allowlist = PRIVATE.merged(checker.Allowlist(literals=(("secret-project", "docs/adr/*.md"),)))
    assert rules("the secret-project plan", allowlist, path="docs/adr/0001-x.md") == []
    assert rules("the secret-project plan", allowlist, path="docs/design/01.md") == ["internal-host"]


def test_a_copyright_line_gets_no_exception() -> None:
    line = "# SPDX-FileCopyrightText: 2026 Name <someone@corp-gateway.example>"
    assert rules(line, PRIVATE) == ["internal-host"]
    assert sorted(rules(f"{line} /home/carol/x", PRIVATE)) == ["home-directory", "internal-host"]


def test_the_findings_name_the_path_the_line_and_the_text() -> None:
    findings = checker.scan_text("a.md", "fine\nsee /home/carol/x\n", EMPTY)
    assert [(f.path, f.line, f.text) for f in findings] == [("a.md", 2, "/home/carol")]


def test_unpublished_files_and_lock_files_are_skipped() -> None:
    for skipped in (
        ".agents/x.md",
        ".claude/hooks/a.py",
        "docs/reviews/CR-001.md",
        "AGENTS.md",
        "CLAUDE.md",
        "uv.lock",
        ".githooks/pre-commit",
        ".github/copilot-instructions.md",
        ".github/instructions/python-tests.instructions.md",
        "scripts/public_strings_allowlist.txt",
    ):
        assert not checker.is_published(skipped)
    for published in ("docs/adr/0001.md", "tests/test_a.py", "AGENTS.md.txt", "docs/reviewsx/a.md", ".github/workflows/ci.yml", "README.md"):
        assert checker.is_published(published)


def test_the_allowlist_file_is_parsed_and_a_malformed_line_is_refused(tmp_path: Path) -> None:
    good = tmp_path / "good.txt"
    good.write_text("# c\nname alice\nliteral x docs/*.md  # why\ndeny host a|b  # why\n\n", encoding="utf-8")
    loaded = checker.load_allowlist(good)
    assert (loaded.names, loaded.literals) == ((("alice", "*"),), (("x", "docs/*.md"),))
    assert [(rule, pattern.pattern) for rule, pattern in loaded.denied] == [("host", "a|b")]
    bad = tmp_path / "bad.txt"
    bad.write_text("nombre secret-project-line\n", encoding="utf-8")
    with pytest.raises(ValueError, match="bad.txt:1") as raised:
        checker.load_allowlist(bad)
    assert "secret-project-line" not in str(raised.value)
    broken = tmp_path / "broken.txt"
    broken.write_text("deny rule secret-project(\n", encoding="utf-8")
    with pytest.raises(ValueError, match="broken.txt:1") as raised:
        checker.load_allowlist(broken)
    assert "secret-project" not in str(raised.value)


def _private(directory: Path) -> Path:
    path = directory / "private.txt"
    path.write_text("deny some-rule never-matches-anything\n", encoding="utf-8")
    return path


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_a_repository_scan_reads_tracked_text_files_only(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "doc.md").write_text("/home/carol/x\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("/home/carol/x\n", encoding="utf-8")
    (tmp_path / "blob.bin").write_bytes(b"\0/home/carol/x")
    (tmp_path / "untracked.md").write_text("/home/carol/x\n", encoding="utf-8")
    _git(tmp_path, "add", "doc.md", "AGENTS.md", "blob.bin")
    assert [(f.path, f.rule) for f in checker.scan_repository(tmp_path, EMPTY)] == [("doc.md", "home-directory")]
    assert checker.main(["--root", str(tmp_path), "--private", str(_private(tmp_path))]) == 1


def test_the_report_names_the_location_and_the_rule_but_not_the_text(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / "doc.md").write_text("see /home/carol/x\n", encoding="utf-8")
    _git(tmp_path, "add", "doc.md")
    private = _private(tmp_path)
    assert checker.main(["--root", str(tmp_path), "--private", str(private)]) == 1
    assert capsys.readouterr().out == "doc.md:1: home-directory\n"
    assert checker.main(["--root", str(tmp_path), "--private", str(private), "--show-text"]) == 1
    assert capsys.readouterr().out == "doc.md:1: home-directory: /home/carol\n"


def test_this_repository_has_nothing_that_must_not_be_published() -> None:
    allowlist = checker.load_allowlist(checker.ALLOWLIST)
    assert checker.scan_repository(ROOT, allowlist) == []
