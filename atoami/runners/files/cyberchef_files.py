# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Place the files of a CyberChef list-of-files output under ``files/`` (docs/mcp/06-evidence-access.md「ファイルの並びの出力」).

The script writes each item of the list as a numbered file and reports the names CyberChef gave them. A name is a string read out
of an archive, that is evidence, so it is only ever treated as a path here, after the rules below, and never by the script. The rules
run in the list's order; an item that breaks one is not written and is reported (``invalid_name`` or ``conflict``), never renamed,
because a corrected name could not be told from another item's.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import platform
import re
import shutil
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

#: The most failure targets listed (``count`` is all of them), as for the other dumps.
MAX_FAILURE_TARGETS: Final = 100
#: The longest name a failure target shows.
MAX_NAME_CHARS: Final = 1024
_MAX_ELEMENT_BYTES = 255
INVALID_NAME = "invalid_name"
CONFLICT = "conflict"

_DRIVE = re.compile(r"[A-Za-z]:")
#: The device names Windows resolves instead of a file, as ``ntpath.isreserved`` has them (Python 3.13; the superscript digits and ``CONIN$``
#: included): the name is the part before the first dot (and before a colon), without the spaces that end it, in any case.
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"{device}{digit}" for device in ("COM", "LPT") for digit in "123456789\u00b9\u00b2\u00b3")}
)
#: ``ERROR_FILENAME_EXCED_RANGE``, what a too long name is on Windows when it is not ``ENAMETOOLONG``.
_WINDOWS_ERROR_FILENAME_EXCED_RANGE = 206
_WINDOWS_BAD_CHARACTERS = frozenset('<>:"|?*')


@dataclass(frozen=True, slots=True)
class Item:
    """One item of the list as the script wrote it: its place in the list, the name CyberChef gave it, its size and where its bytes are."""

    index: int
    name: str
    size: int
    source: Path


@dataclass(slots=True)
class Placement:
    """What :func:`place` did: the files written (path below ``files/`` and the item), and the items it did not write."""

    written: list[tuple[str, Item]] = field(default_factory=list)
    failure_count: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)
    #: What a failure shows of a name, applied to the whole name before it is cut; the paths written use the name as it is.
    shown: Callable[[str], str] = str

    def fail(self, item: Item, reason: str) -> None:
        self.failure_count += 1
        if len(self.failures) < MAX_FAILURE_TARGETS:
            self.failures.append({"name": self.shown(item.name)[:MAX_NAME_CHARS], "reason": reason})

    def dump_failures(self) -> dict[str, Any] | None:
        """The ``dump_failures`` shape the finish record keeps, or ``None`` when every item was written."""
        if not self.failure_count:
            return None
        return {"count": self.failure_count, "targets": self.failures, "tool_messages": []}


def _element_problem(element: str, *, windows: bool) -> bool:
    if element in {"", ".", ".."} or any(unicodedata.category(character) == "Cc" for character in element):
        return True
    if len(element.encode("utf-8", "surrogatepass")) > _MAX_ELEMENT_BYTES:
        return True
    if windows:
        if any(character in _WINDOWS_BAD_CHARACTERS for character in element) or element.endswith((".", " ")):
            return True
        if element.partition(".")[0].partition(":")[0].rstrip(" ").upper() in _WINDOWS_RESERVED:
            return True
    return False


def parse_name(name: str, size: int, *, windows: bool | None = None) -> tuple[tuple[str, ...], bool] | None:
    """The elements of an item's path and whether the item is a directory, or ``None`` when the name cannot be written (rules 1 and 2).

    A trailing ``/`` or ``\\`` marks a directory, which must be empty (size 0).
    """
    windows = platform.system() == "Windows" if windows is None else windows
    is_directory = name.endswith(("/", "\\"))
    body = name[:-1] if is_directory else name
    if is_directory and size != 0:
        return None
    if not body or body[0] in "/\\" or _DRIVE.match(body):
        return None
    elements = tuple(re.split(r"[/\\]", body))
    if any(_element_problem(element, windows=windows) for element in elements):
        return None
    return elements, is_directory


def place(
    items: Iterable[Item], files_dir: Path, *, windows: bool | None = None, same_name_ambiguous: bool = False, shown: Callable[[str], str] = str
) -> Placement:
    """Write the items below ``files_dir`` by the rules of 06章「ファイルの並びの出力」; the items' source files are moved, not copied.

    ``same_name_ambiguous`` is for ``Unzip``, which takes each member's bytes by its name: of items with exactly one name no bytes are known to be
    the first member's, so none of them is written (``conflict``) and the others are written as usual.
    """
    items = list(items)
    names = Counter(item.name for item in items) if same_name_ambiguous else Counter()
    result = Placement(shown=shown)
    #: Folded path -> (the spelling written, whether it is a directory). A name is compared without regard to case: one file on Windows.
    taken: dict[tuple[str, ...], tuple[str, bool]] = {}
    for item in items:
        if names[item.name] > 1:
            result.fail(item, CONFLICT)
            continue
        parsed = parse_name(item.name, item.size, windows=windows)
        if parsed is None:
            result.fail(item, INVALID_NAME)
            continue
        elements, is_directory = parsed
        new = _claim(taken, elements, is_directory=is_directory)
        if new is None:
            result.fail(item, CONFLICT)
            continue
        target = files_dir.joinpath(*elements)
        try:
            _write(item, target, is_directory=is_directory, files_dir=files_dir)
        except OSError as exc:
            # A name the filesystem cannot hold (a path past its limit although every element is short) is the item's, reported as
            # such and never with the OS message, which holds the absolute path; any other failure is the job's.
            if exc.errno not in {errno.ENAMETOOLONG, errno.EINVAL} and getattr(exc, "winerror", None) != _WINDOWS_ERROR_FILENAME_EXCED_RANGE:
                raise
            result.fail(item, INVALID_NAME)
            continue
        taken.update(new)
        if not is_directory:
            result.written.append(("/".join(elements), item))
    return result


def _write(item: Item, target: Path, *, is_directory: bool, files_dir: Path) -> None:
    """Make the directory, or move the item's bytes to ``target``; the directories this made are removed again when it fails."""
    created: list[Path] = []
    parent = target if is_directory else target.parent
    for ancestor in reversed([parent, *parent.parents]):
        if ancestor == files_dir.parent:
            continue
        if not ancestor.exists() and files_dir in (ancestor, *ancestor.parents):
            created.append(ancestor)
    try:
        parent.mkdir(parents=True, exist_ok=True)
        if not is_directory:
            shutil.move(item.source, target)
    except OSError:
        for directory in reversed(created):
            with contextlib.suppress(OSError):
                directory.rmdir()
        raise


def _claim(
    taken: dict[tuple[str, ...], tuple[str, bool]], elements: tuple[str, ...], *, is_directory: bool
) -> dict[tuple[str, ...], tuple[str, bool]] | None:
    """What the item adds to ``taken``, or ``None`` when it meets something already placed (rule 3). Nothing is added on a conflict."""
    added: dict[tuple[str, ...], tuple[str, bool]] = {}
    for depth in range(1, len(elements) + 1):
        key = tuple(element.casefold() for element in elements[:depth])
        element = elements[depth - 1]
        last = depth == len(elements)
        wants_directory = is_directory or not last
        existing = taken.get(key)
        if existing is None:
            added[key] = (element, wants_directory)
            continue
        spelling, existing_directory = existing
        # Another spelling of the same name, a file where a directory is needed, or a second file at the same path.
        if spelling != element or not existing_directory or (last and not is_directory):
            return None
    return added


def file_row(relative_path: str, length: int, sha256: str) -> dict[str, Any]:
    """The row of one written file (06章「出力」)."""
    return {"length": length, "sha256": sha256, "file_output": relative_path}


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
