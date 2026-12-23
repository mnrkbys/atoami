# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Turning the path of an evidence file a tool printed into its path in the artifact (docs/design/10-normalized-schema.md「共通規約」, ADR-0134).

Shared by the runners whose tool prints the full path of each file it read: the EZ Tools (LECmd, JLECmd, PECmd) and Hayabusa.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

#: Recorded once per task when the tool printed a ``source_file`` that is not under the artifact root (docs/design/14 14.2).
W_SOURCE_FILE_OUTSIDE_ARTIFACT: Final = "W_SOURCE_FILE_OUTSIDE_ARTIFACT"

#: Windows's extended-length prefixes: the drive form drops ``\\?\`` and the UNC form ``\\?\UNC\`` becomes ``\\``.
_LONG_UNC_PREFIX: Final = "\\\\?\\UNC\\"
_LONG_PREFIX: Final = "\\\\?\\"


def without_long_prefix(path: str) -> Path:
    """``path`` as a plain path: the extended-length spelling of a drive or UNC path is the same path without it."""
    if path.startswith(_LONG_UNC_PREFIX):
        return Path("\\\\" + path.removeprefix(_LONG_UNC_PREFIX))
    return Path(path.removeprefix(_LONG_PREFIX))


def printed_file(names: dict[str, str], printed: str) -> str:
    """The artifact path of ``printed``, a match of ``path_alternatives(names)`` (which ignores case, and the kind of separator, on Windows)."""
    if printed in names:
        return names[printed]
    return next(relative for known, relative in names.items() if re.fullmatch(_pattern(known), printed, PATH_FLAGS))


def _pattern(path: str) -> str:
    """``path`` as a regular expression; on Windows a plain path's separator is either ``\\`` or ``/`` (an extended-length path takes only ``\\``)."""
    escaped = re.escape(path)
    if sys.platform != "win32" or path.startswith(_LONG_PREFIX):
        return escaped
    return escaped.replace("\\\\", "[\\\\/]")


def printed_files(input_path: Path) -> dict[str, str]:
    """Every file of the input as a tool may print it, with its path in the artifact (``/`` separators).

    A tool that reports a file it could not read prints the path it was given. The server gave it only these, so
    only these name a file: a line that names another path is not a report about the input (ADR-0242). On Windows
    the extended-length spelling is taken too.
    """
    if input_path.is_file():
        found = [(input_path.name, input_path)]
    elif input_path.is_dir():
        found = [(entry.relative_to(input_path).as_posix(), entry) for entry in sorted(input_path.rglob("*")) if entry.is_file()]
    else:
        return {}
    names: dict[str, str] = {}
    for relative, entry in found:
        for root in {input_path.absolute(), input_path.resolve()}:
            printed = str(root if entry == input_path else root / entry.relative_to(input_path))
            for form in _printed_forms(printed):
                names[form] = relative
    return names


def _printed_forms(path: str) -> set[str]:
    """How a tool may print ``path``: as written and, on Windows, in the other of its plain and extended-length spellings."""
    if sys.platform != "win32":
        return {path}
    if path.startswith(_LONG_UNC_PREFIX):
        return {path, "\\\\" + path.removeprefix(_LONG_UNC_PREFIX)}
    if path.startswith(_LONG_PREFIX):
        return {path, path.removeprefix(_LONG_PREFIX)}
    if path.startswith("\\\\"):
        return {path, _LONG_UNC_PREFIX + path[2:]}
    return {path, _LONG_PREFIX + path}


def path_alternatives(paths: Iterable[str]) -> str:
    """A regular expression for any of ``paths``, the longest first so that a name another continues is taken whole; never matches if there are none."""
    return "|".join(_pattern(path) for path in sorted(paths, key=len, reverse=True)) or "(?!)"


#: The flags a pattern over printed paths needs on this host.
PATH_FLAGS: Final = re.MULTILINE | (re.IGNORECASE if sys.platform == "win32" else 0)


def relative_to_root(file: str, *roots: Path) -> str | None:
    """The path of ``file`` under the first of ``roots`` that holds it, with ``/`` separators; None when none does.

    The tools print the full path they read, with the extended-length prefix on a long one, and the root may carry one
    too, so both sides are compared without it. ``Path`` is the analysis host's own, so on Windows the comparison
    ignores case and takes either separator.
    """
    path = without_long_prefix(file)
    for root in roots:
        try:
            relative = path.relative_to(without_long_prefix(str(root)))
        except ValueError:
            continue
        # An artifact that is one file is that file: the path equal to the root is the file itself, by its name.
        return relative.as_posix() if relative.parts else path.name
    return None


class SourceFiles:
    """Turns the ``source_file`` a tool printed into the file's path in the artifact (docs/design/10 「共通規約」, ADR-0134).

    A path that is not under the artifact root keeps the tool's value and is counted, so the task can record it once.
    """

    def __init__(self, root: Path) -> None:
        # The tools may print the resolved path of a root reached through a link.
        self._roots = (root, root.resolve())
        # A tool repeats the path of a file on every row it reads from it, so each distinct path is placed once.
        self._placed: dict[str, str | None] = {}
        self._outside = 0
        self._first_outside: str | None = None

    def relocate(self, records: Iterable[dict[str, Any]], *, column: str = "source_file") -> Iterator[dict[str, Any]]:
        """Yield ``records`` with ``column`` (``source_file`` unless named) relative to the artifact root."""
        for record in records:
            tool_path = str(record[column])
            if tool_path not in self._placed:
                self._placed[tool_path] = relative_to_root(tool_path, *self._roots)
            relative = self._placed[tool_path]
            if relative is None:
                self._outside += 1
                self._first_outside = self._first_outside or tool_path
            else:
                record[column] = relative
            yield record

    def warning(self, *, capability: str, source: str) -> str | None:
        """The ``W_SOURCE_FILE_OUTSIDE_ARTIFACT`` line for the records seen so far, or None when every path was placed."""
        if not self._outside:
            return None
        return f"{W_SOURCE_FILE_OUTSIDE_ARTIFACT}: capability={capability} source={source} count={self._outside} first={self._first_outside}"
