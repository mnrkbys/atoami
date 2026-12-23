# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The CLI parser against chapter 11's command inventory (14.9節 CLI-001..CLI-004).

Drift between the two has no runtime symptom. A reader of the design is promised a
command that does not exist; a reader of the parser finds one with no published
contract. Chapter 11's table is the machine-readable side of that agreement, so it is
parsed here rather than restated: a command added on one side alone has to fail.
"""

# ruff: noqa: S101

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from atoami.cli._parser import _build_parser

ENTRYPOINTS_CHAPTER = Path("docs/design/11-entrypoints.md")

IMPLEMENTED = "実装済み"
PLANNED = "設計済み・未実装"

#: `| `create-case` | 実装済み | ... |` -> ("create-case", "実装済み")
_INVENTORY_ROW = re.compile(r"^\|\s*`([a-z-]+)`\s*\|\s*(実装済み|設計済み・未実装)\s*\|", re.MULTILINE)


def _chapter_table(heading: str) -> str:
    """Return the text from ``heading`` up to the next heading of the same or higher level."""
    chapter = ENTRYPOINTS_CHAPTER.read_text(encoding="utf-8")
    try:
        start = chapter.index(heading)
    except ValueError as exc:  # pragma: no cover -- only reachable if the chapter is restructured
        msg = f"no {heading!r} section found in {ENTRYPOINTS_CHAPTER}"
        raise AssertionError(msg) from exc

    level = heading.split(" ", maxsplit=1)[0]
    next_heading = re.compile(rf"^#{{1,{len(level)}}} ", re.MULTILINE)
    match = next_heading.search(chapter, start + len(heading))
    return chapter[start : match.start() if match else len(chapter)]


def _inventory() -> list[tuple[str, str]]:
    """The (command, state) rows of 11.1節「コマンド一覧と実装状態」, in table order."""
    rows = _INVENTORY_ROW.findall(_chapter_table("### コマンド一覧と実装状態"))
    assert rows, "the inventory table parsed to zero rows; the format changed"
    return rows


def _registered_subcommands(parser: argparse.ArgumentParser) -> set[str]:
    """The subcommand names the parser accepts."""
    actions = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]  # noqa: SLF001 -- argparse exposes no public accessor
    assert len(actions) == 1, "the CLI is expected to have exactly one subcommand group"
    return set(actions[0].choices)


def test_the_inventory_names_each_command_once() -> None:
    """CLI-003: a command listed twice can carry two contradicting contracts.

    The chapter defined `reanalyze` twice, with one copy omitting the host/artifact
    scoping rules.
    """
    commands = [command for command, _ in _inventory()]

    assert sorted(commands) == sorted(set(commands))


def test_every_implemented_command_is_registered_in_the_parser() -> None:
    """CLI-001: the implemented rows are exactly the parser's subcommands."""
    implemented = {command for command, state in _inventory() if state == IMPLEMENTED}

    assert implemented == _registered_subcommands(_build_parser())


def test_no_planned_command_is_registered_in_the_parser() -> None:
    """CLI-002: an unimplemented command must not be accepted as if it worked.

    Registered, it appears in --help and passes argument parsing, and fails only once
    dispatch finds no handler (11.1節).
    """
    planned = {command for command, state in _inventory() if state == PLANNED}
    assert planned, "the inventory is expected to still carry design-complete commands"

    assert planned.isdisjoint(_registered_subcommands(_build_parser()))


def test_setup_tools_subcommands_match_the_contract_table() -> None:
    """CLI-004: 11.1節「`setup-tools`仕様」 lists the same subcommands the parser takes."""
    documented = set(re.findall(r"^\|\s*`(list|install|update|update-rules|pin)`\s*\|", _chapter_table("### `setup-tools`仕様"), re.MULTILINE))

    parser = _build_parser()
    setup_tools = _subparser_of(parser, "setup-tools")

    assert documented == _registered_subcommands(setup_tools)


def _subparser_of(parser: argparse.ArgumentParser, command: str) -> argparse.ArgumentParser:
    for action in parser._actions:  # noqa: SLF001 -- argparse exposes no public accessor
        if isinstance(action, argparse._SubParsersAction) and command in action.choices:
            return action.choices[command]
    pytest.fail(f"{command} is not a registered subcommand")
