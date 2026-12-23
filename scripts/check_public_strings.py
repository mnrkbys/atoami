#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Fail when a tracked file holds a string that must not be published.

The built-in rules look for the home directory of a real user (``/home/<name>``, ``/Users/<name>``, ``C:\\Users\\<name>``,
``/mnt/c/Users/<name>``). A profile name that is a made-up example (``alice``, ``jdoe``, ...) is allowed.

Patterns that name a specific organization, host or person are not kept in the repository, because the repository would then
publish them. They live in a private file the maintainer supplies (``--private FILE``, the environment variable
``PUBLIC_STRINGS_PRIVATE``, or ``~/.config/atoami/private-strings.txt`` when it exists):

    deny <rule name> <regular expression>     a string that must not appear (case-insensitive)
    literal <text> [path glob]                allow this exact match in the files the glob matches

The allowlist in the repository (``scripts/public_strings_allowlist.txt``) has ``name <profile name> [path glob]`` and the same
``literal`` line. The files the repository does not publish (agent configuration, review records) are skipped, so the script
gives the same answer in the private and in the public copy. The report names the file, the line and the rule, not the
matched text, so that a CI log does not repeat what it found (``--show-text`` adds it for local use).

    python scripts/check_public_strings.py [--root DIR] [--private FILE] [--show-text]
"""

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: The paths the public repository does not carry; a file under one of them is not checked.
UNPUBLISHED = (
    ".agents/",
    ".claude/",
    ".codex/",
    ".opencode/",
    ".githooks/",
    ".github/copilot-instructions.md",
    ".github/instructions/",
    "docs/reviews/",
    "AGENTS.md",
    "CLAUDE.md",
)
#: Lock files hold hashes and URLs only; the allowlist names the strings it allows.
SKIPPED_FILES = ("uv.lock", "scripts/public_strings_allowlist.txt")
ALLOWLIST = Path(__file__).resolve().with_name("public_strings_allowlist.txt")
MAX_BYTES = 8 * 1024 * 1024
PRIVATE_ENVIRONMENT = "PUBLIC_STRINGS_PRIVATE"

_NAME = r"(<?[^\s/\\\"'`)>\],;:*|]+)"
PROFILE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("home-directory", re.compile(r"/home/" + _NAME)),
    ("wsl-profile", re.compile(r"/mnt/[a-z]/Users/" + _NAME, re.IGNORECASE)),
    ("macos-profile", re.compile(r"(?<![A-Za-z:])/Users/" + _NAME)),
    ("windows-profile", re.compile(r"[A-Za-z]:\\{1,4}Users\\{1,4}" + _NAME)),
)
#: Placeholders in documentation start with one of these.
PLACEHOLDER_START = ("<", "{", "$", "%", "*", "[")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    text: str


@dataclass(frozen=True)
class Allowlist:
    names: tuple[tuple[str, str], ...] = ()
    literals: tuple[tuple[str, str], ...] = ()
    denied: tuple[tuple[str, re.Pattern[str]], ...] = ()

    def allows_name(self, name: str, path: str) -> bool:
        return any(name.lower() == value.lower() and fnmatch.fnmatchcase(path, glob) for value, glob in self.names)

    def allows_literal(self, text: str, path: str) -> bool:
        return any(text.lower() == value.lower() and fnmatch.fnmatchcase(path, glob) for value, glob in self.literals)

    def merged(self, other: "Allowlist") -> "Allowlist":
        return Allowlist(self.names + other.names, self.literals + other.literals, self.denied + other.denied)


def load_allowlist(path: Path) -> Allowlist:
    """Read ``name``, ``literal`` and ``deny`` lines (see the module docstring); ``#`` starts a comment."""
    names: list[tuple[str, str]] = []
    literals: list[tuple[str, str]] = []
    denied: list[tuple[str, re.Pattern[str]]] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.split(" #", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        kind, _, rest = line.partition(" ")
        parts = rest.split()
        if kind == "deny" and len(parts) >= 2:  # noqa: PLR2004 -- the rule name and the expression
            try:
                denied.append((parts[0], re.compile(rest.split(maxsplit=1)[1], re.IGNORECASE)))
            except re.error:
                msg = f"{path}:{number}: the regular expression of a 'deny' rule does not compile"
                raise ValueError(msg) from None
        elif kind in {"name", "literal"} and len(parts) in {1, 2}:
            (names if kind == "name" else literals).append((parts[0], parts[1] if len(parts) == 2 else "*"))  # noqa: PLR2004 -- the optional glob
        else:
            # The line is not quoted: a private file may be malformed with a private pattern on it, and the message reaches logs.
            msg = f"{path}:{number}: expected 'name|literal <value> [path glob]' or 'deny <rule name> <regular expression>'"
            raise ValueError(msg)
    return Allowlist(tuple(names), tuple(literals), tuple(denied))


def private_patterns_file(argument: Path | None) -> Path | None:
    if argument is not None:
        return argument
    from_environment = os.environ.get(PRIVATE_ENVIRONMENT)
    if from_environment:
        return Path(from_environment)
    default = Path.home() / ".config" / "atoami" / "private-strings.txt"
    return default if default.is_file() else None


def is_published(path: str) -> bool:
    if path in SKIPPED_FILES or path.endswith(".lock"):
        return False
    return not any(path == prefix or (prefix.endswith("/") and path.startswith(prefix)) for prefix in UNPUBLISHED)


def scan_text(path: str, text: str, allowlist: Allowlist) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for rule, pattern in PROFILE_RULES:
            for match in pattern.finditer(line):
                name = match.group(1).rstrip(".")
                if not any(c.isalnum() for c in name) or name.startswith(PLACEHOLDER_START) or allowlist.allows_name(name, path):
                    continue
                findings.append(Finding(path, number, rule, match.group(0)))
        for rule, pattern in allowlist.denied:
            findings.extend(
                Finding(path, number, rule, match.group(0)) for match in pattern.finditer(line) if not allowlist.allows_literal(match.group(0), path)
            )
    return findings


def tracked_files(root: Path) -> list[str]:
    completed = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)  # noqa: S607 -- git from PATH
    return [name for name in completed.stdout.decode("utf-8").split("\0") if name]


def scan_repository(root: Path, allowlist: Allowlist) -> list[Finding]:
    findings: list[Finding] = []
    for name in tracked_files(root):
        if not is_published(name):
            continue
        path = root / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
            continue
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        findings.extend(scan_text(name, data.decode("utf-8", errors="replace"), allowlist))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="repository root (default: this repository)")
    parser.add_argument("--private", type=Path, help=f"file of private patterns (default: ${PRIVATE_ENVIRONMENT}, then the maintainer's config file)")
    parser.add_argument("--show-text", action="store_true", help="print the matched text too (not for CI logs)")
    args = parser.parse_args(argv)
    allowlist = load_allowlist(ALLOWLIST)
    private = private_patterns_file(args.private)
    if private is not None:
        allowlist = allowlist.merged(load_allowlist(private))
    findings = scan_repository(args.root, allowlist)
    for finding in findings:
        suffix = f": {finding.text}" if args.show_text else ""
        print(f"{finding.path}:{finding.line}: {finding.rule}{suffix}")
    if findings:
        print(f"{len(findings)} string(s) that must not be published (a made-up example goes into {ALLOWLIST.name})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
