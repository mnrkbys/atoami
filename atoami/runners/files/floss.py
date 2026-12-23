# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``floss.strings`` (docs/mcp/06-evidence-access.md「FLOSS」, ADR-0169).

The argument table with the check every request passes, the columns, the argv of ``floss`` and the conversion of its JSON
document into rows: one row is one string. Nothing here opens a job, a case or a process:
:mod:`atoami.runners.files.file_job` runs the command and stores the rows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import AdhocParamError, ArgSpec, validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: The catalog's name of the tool, and the key ``tools.yaml`` and the access log know ``floss`` by.
TOOL = "floss.strings"
TOOLS_KEY = "floss"
DISPLAY_NAME = "FLOSS"

#: The kinds of string ``kinds`` may name, in the order ``floss`` lists them (06章「FLOSS」).
KINDS: tuple[str, ...] = ("static", "stack", "tight", "decoded")

MIN_LENGTH_RANGE = (2, 1024)

#: A request that names more kinds than exist is refused, so a log never needs to keep more than this many.
MAX_LOGGED_KINDS = len(KINDS)

#: The arguments of ``floss.strings``, as the table of 06章「FLOSS」 lists them. ``kinds`` is also checked for duplicates.
ARGS: dict[str, ArgSpec] = {
    "kinds": ArgSpec("string_array", max_items=len(KINDS), max_bytes=16),
    "min_length": ArgSpec("integer", minimum=MIN_LENGTH_RANGE[0], maximum=MIN_LENGTH_RANGE[1]),
    "format": ArgSpec("enum", choices=("auto", "pe", "sc32", "sc64")),
}

#: The columns of a row, declared here because ``floss`` prints no header (06章「FLOSS」).
COLUMNS: tuple[tuple[str, str], ...] = (
    ("kind", "text"),
    ("string", "text"),
    ("length", "integer"),
    ("encoding", "text"),
    ("offset", "integer"),
    ("function", "integer"),
    ("address", "integer"),
    ("string_address", "integer"),
    ("string_address_type", "text"),
)

_E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"
_KINDS_FIELD = "kinds"

#: Where each kind of row is in the document: the list's key in ``strings``, and which of a string's own keys fill the columns.
_LISTS = (
    ("static", "static_strings"),
    ("stack", "stack_strings"),
    ("tight", "tight_strings"),
    ("decoded", "decoded_strings"),
    ("language", "language_strings"),
)


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run, as :class:`AdhocParamError` naming the offending argument."""
    _, arguments = validate_each_argument({TOOL: ARGS}, tool, args)
    kinds = arguments.get("kinds")
    if kinds is None:
        return
    for index, kind in enumerate(kinds):
        if kind not in KINDS:
            field = f"{_KINDS_FIELD}[{index}]"
            msg = f"{field} must be one of {', '.join(KINDS)}"
            raise AdhocParamError(field, msg)
    if len(set(kinds)) != len(kinds):
        msg = f"{_KINDS_FIELD} must not name a kind twice"
        raise AdhocParamError(_KINDS_FIELD, msg)


def build_command(*, floss_path: Path, target: Path, args: dict[str, Any]) -> list[str]:
    """The argv of ``floss``: JSON on standard output, quiet, no progress, and ``-L`` always (the time bound is the timeout).

    ``--only`` is always added, with all four kinds when the request gave no ``kinds``: without it, on a file ``floss`` takes for
    Go or Rust it turns the stack, tight and decoded strings off when its standard output is not a terminal. ``-n`` is added
    only when the request gave ``min_length``.
    """
    command = [str(floss_path), "-j", "-q", "--disable-progress", "-L", "--only", *args.get("kinds", KINDS)]
    if "min_length" in args:
        command += ["-n", str(args["min_length"])]
    return [*command, "--format", args.get("format", "auto"), str(target)]


def tool_version(output: str) -> str | None:
    """The version in ``floss --version``'s output (``floss 3.2.0``, possibly ``v3.2.0-0-g…``), or ``None``."""
    words = output.split()
    return words[-1].removeprefix("v") if words else None


def _mismatch(detail: str) -> ValueError:
    return ValueError(f"{_E_SCHEMA_MISMATCH}: {TOOL}: {detail}")


def _row(kind: str, item: dict[str, Any]) -> dict[str, Any]:
    """One string as a row; the columns each kind has are the ones its own keys fill, the rest are missing."""
    text = item.get("string")
    row: dict[str, Any] = {
        "kind": kind,
        "string": text,
        "length": len(text) if isinstance(text, str) else None,  # code points, so a `where` can drop short strings
        "encoding": item.get("encoding"),
        "offset": item.get("offset") if kind in {"static", "language"} else None,
        "function": None,
        "address": None,
        "string_address": None,
        "string_address_type": None,
    }
    if kind in {"stack", "tight"}:
        row["function"], row["address"] = item.get("function"), item.get("program_counter")
    elif kind == "decoded":
        row["function"], row["address"] = item.get("decoding_routine"), item.get("decoded_at")
        row["string_address"], row["string_address_type"] = item.get("address"), item.get("address_type")
    return row


def rows(document: object) -> Iterator[dict[str, Any]]:
    """The rows of ``floss -j``'s document, the kinds in the order of :data:`_LISTS`; a kind the run did not look for has no list or an empty one."""
    strings = document.get("strings") if isinstance(document, dict) else None
    if not isinstance(strings, dict):
        msg = "the document has no strings object"
        raise _mismatch(msg)
    for kind, key in _LISTS:
        items = strings.get(key) or []
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            msg = f"{key} is not a list of objects"
            raise _mismatch(msg)
        for item in items:
            yield _row(kind, item)
