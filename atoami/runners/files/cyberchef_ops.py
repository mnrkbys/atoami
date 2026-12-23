# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The operations ``cyberchef.bake`` runs (docs/mcp/06-evidence-access.md「CyberChef」のレシピ, ADR-0183).

A recipe may name every operation the pinned CyberChef's Node API can run in a recipe, except the ones listed here. Two lists
decide it, and both are looked at again whenever the pinned version changes (an operation that is new may reach the network):

* :data:`EXCLUDED_OPERATIONS`, in code: what a recipe may not name although the Node API has it or a stub of it.
* ``cyberchef_operations.json``, beside this module: the operations the pinned version's Node API resolves in a recipe, with the name
  CyberChef shows for each, the ones whose output is a list of files, and the arguments that take one of a fixed list of strings. It is the output of ``node cyberchef_runner.mjs --operations <install directory>`` for the pinned version,
  and a test compares the two, so a version cannot be pinned without it. Acceptance reads this file and never the installation: what
  is accepted does not depend on a setup run that is moving the installation, and the names kept in the records are these.

``OperationConfig.json`` is not that list: of its 505 names 6 cannot be resolved by the Node API and 4 are flow-control operations it
refuses in a recipe.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

#: Operations that reach the network (CyberChef's other operations transform bytes in memory).
NETWORK_OPERATIONS: tuple[str, ...] = ("HTTP request", "DNS over HTTPS")

#: Operations the Node API does not have: the flow-control operations the Node API leaves to JavaScript, the JavaScript
#: operations that do not work in a module, and the one that only highlights syntax in a browser.
NODE_API_ABSENT_OPERATIONS: tuple[str, ...] = (
    "Fork",
    "Merge",
    "Jump",
    "Conditional Jump",
    "Label",
    "Comment",
    "JavaScript Beautify",
    "JavaScript Minify",
    "JavaScript Parser",
    "Syntax highlighter",
)

#: What a recipe may not name, by CyberChef's own spelling.
EXCLUDED_OPERATIONS: tuple[str, ...] = (*NETWORK_OPERATIONS, *NODE_API_ABSENT_OPERATIONS)

#: The pinned version's operations (see the module docstring).
ROSTER = Path(__file__).with_name("cyberchef_operations.json")

#: Where the installed CyberChef's ``package.json`` is, relative to ``tools.cyberchef``: what says CyberChef is installed there.
INSTALLED_PACKAGE = Path("node_modules", "cyberchef", "package.json")

_SEPARATORS = re.compile(r"[/\s.-]")


def sanitise(name: str) -> str:
    """The form CyberChef's Node API compares operation names in (``apiUtils.sanitise``): no spaces, dots, dashes or slashes, lower case.

    ``To Base64``, ``toBase64`` and ``ToBase64`` are one operation to it, and so they are here.
    """
    return _SEPARATORS.sub("", name).lower()


@cache
def roster() -> dict[str, object]:
    """The packaged roster: ``{"cyberchef": <version>, "operations": {<sanitised name>: <the name CyberChef shows>}}``."""
    document = json.loads(ROSTER.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("operations"), dict):
        msg = f"{ROSTER.name} is not a CyberChef operation roster"
        raise TypeError(msg)
    return document


def pinned_version() -> str:
    """The CyberChef version the roster was made for."""
    return str(roster()["cyberchef"])


def allowed_operations() -> dict[str, str]:
    """The names a recipe may use, as ``{sanitised name: the name CyberChef shows}``: the roster less :data:`EXCLUDED_OPERATIONS`."""
    excluded = {sanitise(name) for name in EXCLUDED_OPERATIONS}
    operations = roster()["operations"]
    assert isinstance(operations, dict)  # noqa: S101 -- checked by roster()
    return {sanitised: str(shown) for sanitised, shown in operations.items() if sanitised not in excluded}


@dataclass(frozen=True, slots=True)
class FixedChoice:
    """An argument that takes one of a fixed list of strings: its position in the operation's args, its name, and the choices."""

    index: int
    name: str
    values: tuple[str, ...]


def fixed_choice_arguments() -> dict[str, tuple[FixedChoice, ...]]:
    """The arguments that take one of a fixed list of strings, by sanitised operation name, from the packaged roster.

    CyberChef compares such an argument with ``===``, so a value of another type (SHA2's ``256`` for ``"256"``) matches no choice and the
    operation runs as if another had been chosen, without an error. Acceptance refuses it instead.
    """
    choices = roster().get("choices", {})
    assert isinstance(choices, dict)  # noqa: S101 -- the roster is made by cyberchef_runner.mjs --operations
    return {
        name: tuple(FixedChoice(int(entry["index"]), str(entry["name"]), tuple(entry["values"])) for entry in entries)
        for name, entries in choices.items()
    }


def file_list_operations() -> frozenset[str]:
    """The sanitised names of the operations whose output is a list of files (``Unzip``, ``Untar``, ...), from the packaged roster.

    Only the last operation of a recipe may be one: the Node API turns a list of files into one byte per file when it hands the list on.
    """
    names = roster().get("file_lists", [])
    assert isinstance(names, list)  # noqa: S101 -- the roster is made by cyberchef_runner.mjs --operations
    return frozenset(str(name) for name in names)
