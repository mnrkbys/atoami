# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``capa.scan`` (docs/mcp/06-evidence-access.md「capa」, ADR-0169).

The argument table, the columns, the argv of ``capa`` and the conversion of its JSON document into rows: one row is one
match of one rule. The tree of features that made a match hold is not returned; the whole document stays in the job
directory as ``output.json``. Nothing here opens a job, a case or a process:
:mod:`atoami.runners.files.file_job` runs the command and stores the rows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import ArgSpec, validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: The catalog's name of the tool, and the key ``tools.yaml`` and the access log know ``capa`` by.
TOOL = "capa.scan"
TOOLS_KEY = "capa"
DISPLAY_NAME = "capa"

#: The arguments of ``capa.scan``, as the table of 06章「capa」 lists them. Both default to ``auto``.
ARGS: dict[str, ArgSpec] = {
    "format": ArgSpec("enum", choices=("auto", "pe", "dotnet", "elf", "sc32", "sc64")),
    "os": ArgSpec("enum", choices=("auto", "windows", "linux", "macos")),
}

#: The columns of a row, declared here because ``capa`` prints no header (06章「capa」).
COLUMNS: tuple[tuple[str, str], ...] = (
    ("rule", "text"),
    ("namespace", "text"),
    ("scope", "text"),
    ("is_library", "boolean"),
    ("attack", "text"),
    ("mbc", "text"),
    ("address_type", "text"),
    ("address", "integer"),
)

_E_SCHEMA_MISMATCH = "E_SCHEMA_MISMATCH"


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run, as :class:`AdhocParamError` naming the offending argument."""
    validate_each_argument({TOOL: ARGS}, tool, args)


def build_command(*, capa_path: Path, target: Path, args: dict[str, Any]) -> list[str]:
    """The argv of ``capa``: JSON on standard output, quiet, with the format and the OS (``auto`` when the request gave none)."""
    return [str(capa_path), "-j", "-q", "--format", args.get("format", "auto"), "--os", args.get("os", "auto"), str(target)]


def tool_version(output: str) -> str | None:
    """The version in ``capa --version``'s output (``capa 10.0.0``), or ``None`` when it is not there."""
    words = output.split()
    return words[-1] if words else None


def _mismatch(detail: str) -> ValueError:
    return ValueError(f"{_E_SCHEMA_MISMATCH}: {TOOL}: {detail}")


def _joined(items: object, keys: tuple[str, ...]) -> str | None:
    """Entries ``<id> <part>::<part>[::<part>]`` joined by ``; ``; ``None`` for none."""
    if not items:
        return None
    if not isinstance(items, list):
        msg = f"{items!r} is not a list of ATT&CK or MBC entries"
        raise _mismatch(msg)
    entries = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            msg = f"{item!r} is not an ATT&CK or MBC entry"
            raise _mismatch(msg)
        parts = [str(item[key]) for key in keys if item.get(key)]
        entries.append(f"{item['id']} {'::'.join(parts)}")
    return "; ".join(entries)


def _address(match: object) -> tuple[str, int | None]:
    """The kind of a match's address as ``capa`` names it, and its number when the kind has exactly one."""
    address = match[0] if isinstance(match, list) and match else None
    if not isinstance(address, dict) or not isinstance(address.get("type"), str):
        msg = f"{match!r} is not a match with an address"
        raise _mismatch(msg)
    value = address.get("value")
    return address["type"], value if isinstance(value, int) and not isinstance(value, bool) else None


def rows(document: object) -> Iterator[dict[str, Any]]:
    """The rows of ``capa -j``'s document: one per match of each rule that capa itself did not make up.

    A rule it generates to split another (``meta.is_subscope_rule``) is no row; a library rule is one, marked by ``is_library``.
    """
    rules = document.get("rules") if isinstance(document, dict) else None
    if not isinstance(rules, dict):
        msg = "the document has no rules object"
        raise _mismatch(msg)
    for name, rule in rules.items():
        meta = rule.get("meta") if isinstance(rule, dict) else None
        matches = rule.get("matches") if isinstance(rule, dict) else None
        if not isinstance(meta, dict) or not isinstance(matches, list):
            msg = f"rule {name!r} has no meta object and list of matches"
            raise _mismatch(msg)
        if meta.get("is_subscope_rule") is True:
            continue
        scopes = meta.get("scopes")
        static_scope = scopes.get("static") if isinstance(scopes, dict) else None
        common = {
            "rule": meta.get("name", name),
            "namespace": meta.get("namespace"),
            "scope": static_scope,
            "is_library": bool(meta.get("lib", False)),
            "attack": _joined(meta.get("attack"), ("tactic", "technique", "subtechnique")),
            "mbc": _joined(meta.get("mbc"), ("objective", "behavior", "method")),
        }
        for match in matches:
            address_type, address = _address(match)
            yield {**common, "address_type": address_type, "address": address}
