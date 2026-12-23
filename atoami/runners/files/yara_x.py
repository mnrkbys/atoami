# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``yara_x.scan`` (docs/mcp/06-evidence-access.md「YARA-X」, ADR-0167).

The argument table with the check every request passes, the argv of the two ``yr`` runs, and the conversion of
``yr scan``'s ndjson into rows. Nothing here opens a job, a case or a process: acceptance, the worker and
:mod:`atoami.runners.files.file_job` build on these parts.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import AdhocParamError, ArgSpec, validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from pathlib import Path

#: The catalog's name of the tool, and the key ``tools.yaml`` and the access log know ``yr`` by.
SCAN_TOOL = "yara_x.scan"
TOOLS_KEY = "yara_x"
DISPLAY_NAME = "YARA-X"

#: The most bytes of ``rules`` (06章「YARA-X」).
MAX_RULES_BYTES = 262_144

#: What the worker writes the rules to and compiles them into, in the job directory (09章「`adhoc/`」).
RULES_FILENAME = "rules.yar"
COMPILED_FILENAME = "rules.yarc"

#: What the worker lists a directory scan's files in, one absolute path per line, and hands to ``yr scan --scan-list``.
TARGETS_FILENAME = "targets.txt"

#: How much of ``yr compile``'s standard error the end of a job with invalid rules keeps (06章「YARA-X」).
MAX_DIAGNOSTIC_CHARS = 2000

#: The failure of an output that is not what ``yr scan --output-format ndjson`` prints.
E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"

#: The arguments of ``yara_x.scan``, as the table of 06章「YARA-X」 lists them. ``rules`` is the source and ``rule_set`` a name
#: the server resolves (:mod:`atoami.runners.files.yara_rule_sets`): no argument names a file. Exactly one of the two is given.
ARGS: dict[str, ArgSpec] = {
    "rules": ArgSpec("string", max_bytes=MAX_RULES_BYTES),
    "rule_set": ArgSpec("string"),
    "relaxed_re_syntax": ArgSpec("boolean"),
}

#: The columns of a row, declared here because ``yr`` prints no header (06章「YARA-X」).
COLUMNS: tuple[tuple[str, str], ...] = (
    ("path", "text"),
    ("rule", "text"),
    ("tags", "text"),
    ("meta", "text"),
    ("pattern", "text"),
    ("offset", "integer"),
    ("match", "text"),
)

#: YARA-X's ``include`` reads any file, absolute paths included, and shows the start of what it cannot read as a rule.
#: The text is refused wherever it stands: telling the statement from a comment or a string means parsing YARA, and a
#: disagreement with the parser would be the way past (06章「YARA-X」).
_REFUSED_TEXT = "include"
RULES_FIELD = "rules"
RULE_SET_FIELD = "rule_set"


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run, as :class:`AdhocParamError` naming the offending argument."""
    _, arguments = validate_each_argument({SCAN_TOOL: ARGS}, tool, args)
    if (RULES_FIELD in arguments) == (RULE_SET_FIELD in arguments):
        msg = f"give exactly one of {RULES_FIELD} (the rules' source) and {RULE_SET_FIELD} (the name of a rule set of the server)"
        raise AdhocParamError(RULES_FIELD, msg)
    if _REFUSED_TEXT in arguments.get(RULES_FIELD, ""):
        msg = (
            f"rules must not contain the text {_REFUSED_TEXT!r}, wherever it stands (a comment and a string included): "
            "YARA-X's include reads files of this machine; write a string you look for as a hex string"
        )
        raise AdhocParamError(RULES_FIELD, msg)


def build_compile_command(*, yr_path: Path, relaxed_re_syntax: bool, rule_files: Sequence[Path] = ()) -> list[str]:
    """The argv of ``yr compile``, run in the job directory.

    The request's rules and the compiled form are named relative to it (:data:`RULES_FILENAME`, :data:`COMPILED_FILENAME`), so
    that ``yr``'s diagnostics, which the job's end carries to the client, never show where the server keeps its jobs. A rule
    set's files are read where the operator put them, so they are given as they are (their diagnostics stay on the server).
    ``yr`` looks for an ``include``d file in the working directory, which is the job directory, so each directory a rule file
    is in is given as a place to look, in the order of the files; a relative ``include`` then finds what lies beside its file.
    """
    command = [str(yr_path), "compile"]
    if relaxed_re_syntax:
        command.append("--relaxed-re-syntax")
    for directory in dict.fromkeys(file.parent for file in rule_files):
        command += ["--include-dir", str(directory)]
    sources = [str(file) for file in rule_files] or [RULES_FILENAME]
    return [*command, "--output", COMPILED_FILENAME, *sources]


def build_scan_command(*, yr_path: Path, target: Path | None = None) -> list[str]:
    """The argv of ``yr scan`` over the compiled rules and the one file (or, with no ``target``, the files of :data:`TARGETS_FILENAME`), run in the job directory.

    No module data, no defined variables, no threads, and never ``--recursive``: the worker names every file itself. ``yr`` and
    the file are absolute paths; the compiled rules and the list are named relative to the job directory.
    """
    listed = target is None
    return [
        str(yr_path),
        "scan",
        "--compiled-rules",
        "--output-format",
        "ndjson",
        "--print-strings",
        "--print-tags",
        "--print-meta",
        "--disable-console-logs",
        *(["--scan-list"] if listed else []),
        COMPILED_FILENAME,
        TARGETS_FILENAME if target is None else str(target),
    ]


def tool_version(output: str) -> str | None:
    """The version in ``yr --version``'s output (``yara-x-cli 1.24.0``), or ``None`` when it is not there."""
    words = output.split()
    return words[-1] if words else None


def _mismatch(detail: str) -> ValueError:
    return ValueError(f"{E_SCHEMA_MISMATCH}: {SCAN_TOOL}: {detail}")


def _meta(entries: list[list[Any]]) -> str | None:
    """A rule's metadata as ``key=value`` joined by ``"; "``, in the order and form ``yr`` printed it; ``None`` for none.

    A string is kept as it is; a number or a boolean is written as JSON writes it.
    """
    return "; ".join(f"{key}={value if isinstance(value, str) else json.dumps(value)}" for key, value in entries) or None


def rows(lines: Iterable[str], *, path_of: Callable[[str], str] = str) -> Iterator[dict[str, Any]]:
    """The rows of ``yr scan``'s ndjson: one per matched string of a matched rule, and one for a rule matched with none.

    A rule that matched on its condition alone has no string to name, so its pattern, offset and match are null; a rule
    without a match gives no row. ``tags`` is the rule's tags joined by a space, null for none. ``path`` is the file ``yr``
    printed, as ``path_of`` writes it.
    """
    for line in lines:
        if not line.strip():
            continue
        try:
            scanned = json.loads(line)
            path = path_of(scanned["path"])
            for rule in scanned["rules"]:
                tags = " ".join(rule["tags"]) or None
                meta = _meta(rule.get("meta") or [])
                strings = rule["strings"]
                common = {"path": path, "rule": rule["identifier"], "tags": tags, "meta": meta}
                if not strings:
                    yield {**common, "pattern": None, "offset": None, "match": None}
                for string in strings:
                    yield {
                        **common,
                        "pattern": string["identifier"],
                        "offset": string["offset"],
                        "match": string["match"],
                    }
        except (ValueError, KeyError, TypeError) as exc:
            msg = f"a line is not the ndjson of a scan: {exc}"
            raise _mismatch(msg) from None
