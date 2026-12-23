# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``die.scan`` and ``die.entropy`` (docs/mcp/06-evidence-access.md「Detect It Easy」, ADR-0169).

The columns, the argv of ``diec`` and the conversion of its JSON documents into rows: a detection is a row for ``die.scan``,
a part of the file is a row for ``die.entropy``. The tools take no argument. Nothing here opens a job, a case or a process:
:mod:`atoami.runners.files.file_job` runs the command and stores the rows.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: The catalog's names of the tools, and the key ``tools.yaml`` and the access log know ``diec`` by.
SCAN_TOOL = "die.scan"
ENTROPY_TOOL = "die.entropy"
TOOLS = (SCAN_TOOL, ENTROPY_TOOL)
TOOLS_KEY = "die"
DISPLAY_NAME = "Detect It Easy"

#: The columns of each tool, declared here because ``diec`` prints no header (06章「Detect It Easy」).
COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    SCAN_TOOL: (
        ("file_type", "text"),
        ("parent_file_part", "text"),
        ("offset", "integer"),
        ("size", "integer"),
        ("type", "text"),
        ("name", "text"),
        ("version", "text"),
        ("info", "text"),
        ("string", "text"),
    ),
    ENTROPY_TOOL: (("name", "text"), ("offset", "integer"), ("size", "integer"), ("entropy", "real"), ("status", "text")),
}

_E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"
_VERSION = re.compile(r"\d+(?:\.\d+)+")


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run: the tool must be one of these, and it takes no argument."""
    validate_each_argument({name: {} for name in TOOLS}, tool, args)


def build_command(*, diec_path: Path, target: Path, tool: str) -> list[str]:
    """The argv of ``diec``: JSON on standard output; ``-d`` (deep scan), ``-u`` (heuristic scan) and ``-b`` (verbose) always for ``die.scan``, ``-e`` for ``die.entropy``."""
    options = ["-j", "-d", "-u", "-b"] if tool == SCAN_TOOL else ["-j", "-e"]
    return [str(diec_path), *options, str(target)]


def tool_version(output: str) -> str | None:
    """The first version number in ``diec --version``'s output, or ``None`` when it has none."""
    found = _VERSION.search(output)
    return found.group(0) if found else None


def _mismatch(tool: str, detail: str) -> ValueError:
    return ValueError(f"{_E_SCHEMA_MISMATCH}: {tool}: {detail}")


def _number(tool: str, name: str, value: object) -> int | None:
    """An integer ``diec`` prints as a decimal string (``"offset": "0"``) or as a number; missing stays missing."""
    if value is None or value == "":
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    msg = f"{name} is not a number: {value!r}"
    raise _mismatch(tool, msg)


def _objects(tool: str, value: object, what: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        msg = f"{what} is not a list of objects"
        raise _mismatch(tool, msg)
    return value


def scan_rows(document: object) -> Iterator[dict[str, Any]]:
    """The rows of ``diec -j -d -u -b``'s document: one per detection (``detects[].values[]``), repeating its part's values.

    A part with no detection is one row whose ``type`` and after are missing. A heuristic detection keeps the ``~``
    ``diec`` puts at the start of its ``type``.
    """
    tool = SCAN_TOOL
    if not isinstance(document, dict):
        msg = "the document is not an object"
        raise _mismatch(tool, msg)
    for part in _objects(tool, document.get("detects"), "detects"):
        common = {
            "file_type": part.get("filetype"),
            "parent_file_part": part.get("parentfilepart"),
            "offset": _number(tool, "offset", part.get("offset")),
            "size": _number(tool, "size", part.get("size")),
        }
        values = _objects(tool, part.get("values"), "values")
        for value in values or [{}]:
            yield {**common, **{key: value.get(key) for key in ("type", "name", "version", "info", "string")}}


def entropy_rows(document: object, file_size: int) -> Iterator[dict[str, Any]]:
    """The rows of ``diec -j -e``'s document: the whole file first (no ``name``, offset 0, ``size`` the file's, ``total``), then each part.

    The size of the file is not in ``diec``'s document; it is the size of the file the job read.
    """
    tool = ENTROPY_TOOL
    if not isinstance(document, dict) or "total" not in document:
        msg = "the document has no total entropy"
        raise _mismatch(tool, msg)
    yield {"name": None, "offset": 0, "size": file_size, "entropy": document["total"], "status": document.get("status")}
    for record in _objects(tool, document.get("records"), "records"):
        yield {key: record.get(key) for key in ("name", "offset", "size", "entropy", "status")}
