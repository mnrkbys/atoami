# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Reads the VBA source of one Office file with olevba, in a process of its own.

``python -m atoami.runners.office.child <input> <name> <modules.jsonl> <report.json>``: one JSON line per module goes to the
third argument as it is read, and what could not be read to the fourth. ``name`` stands for the input in every message, so
that no path of the analysis host is recorded. The parent bounds the memory and the time of this process.

Only ``extract_macros`` of a parser with p-code disabled is called: ``detect_macros`` would also read Excel 4.0 macros and
add them as a module of their own (docs/design/10-normalized-schema.md 10.17).
"""

from __future__ import annotations

import io
import json
import logging
import sys
import zipfile
from pathlib import Path
from typing import IO, Any

import msoffcrypto
import olefile
from oletools import olevba

_MESSAGE_CHARS = 300
#: What olevba names the modules it makes up itself; none of them is source.
_SYNTHETIC = frozenset({"xlm_macro", "VBA P-code"})


class _Errors(logging.Handler):
    """The ERROR records of olevba, without their tracebacks."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(_first_line(record.getMessage()))


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0][:_MESSAGE_CHARS] if lines else ""


def _is_encrypted(data: bytes) -> bool:
    """True only when msoffcrypto says so: a format it does not handle (a bare VBA project) says nothing."""
    try:
        return bool(msoffcrypto.OfficeFile(io.BytesIO(data)).is_encrypted())
    except Exception:  # noqa: BLE001 -- the probe raises many types for what it does not know
        return False


def _unopened_members(data: bytes, parser: Any) -> list[str]:  # noqa: ANN401 -- olevba has no types
    """The OLE members of a ZIP that olevba skipped: it says so only at INFO."""
    if parser.type != olevba.TYPE_OpenXML:
        return []
    opened = [sub.filename for sub in parser.ole_subfiles]
    missing = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            try:
                with archive.open(info) as member:
                    is_ole = member.read(len(olefile.MAGIC)) == olefile.MAGIC
            except Exception:  # noqa: BLE001 -- a member that cannot be read cannot be called harmless
                missing.append(info.filename)
                continue
            if is_ole and info.filename not in opened:
                missing.append(info.filename)
    return missing


def _listed_modules(sub: Any, project: tuple[str, str, str]) -> set[str]:  # noqa: ANN401
    """The module names the PROJECT stream of ``project`` lists, in lower case."""
    root, project_path, dir_path = project
    parsed = olevba.VBA_Project(sub.ole_file, root, project_path, dir_path, relaxed=True)
    parsed.parse_project_stream()
    return set(parsed.module_ext)


def _read(sub: Any, member: str, output: IO[str], problems: list[str]) -> None:  # noqa: ANN401
    """Write the modules of one OLE parser and say which listed modules did not come."""
    projects = sub.find_vba_projects()
    roots = sorted((project[0] for project in projects), key=len, reverse=True)
    found: dict[str, set[str]] = {root: set() for root in roots}
    for _, stream, filename, code in sub.extract_macros():
        if stream in _SYNTHETIC:
            continue
        root = next((r for r in roots if stream.startswith(f"{r}VBA/")), None)
        name, dot, extension = filename.rpartition(".")
        if root is None or not dot:
            name, extension = filename, ""
        if root is not None:
            found[root].add(name.lower())
        row = {
            "container_member": member,
            "project_root": root or "",
            "module_stream": stream,
            "module_name": name,
            "module_type": extension,
            "code": code,
        }
        output.write(json.dumps(row) + "\n")
    for project in projects:
        try:
            missing = _listed_modules(sub, project) - found[project[0]]
        except Exception as exc:  # noqa: BLE001 -- olevba raises what the broken stream leads it to
            problems.append(f"a VBA project could not be checked: {type(exc).__name__}")
            continue
        if missing:
            problems.append(f"{len(missing)} modules of a VBA project were not extracted")


def read_file(source: Path, name: str, output: IO[str]) -> dict[str, Any]:
    """Write the modules of ``source`` to ``output`` and return what was not read."""
    data = source.read_bytes()
    report: dict[str, Any] = {"encrypted": _is_encrypted(data), "problems": []}
    errors = _Errors()
    log = logging.getLogger("olevba")
    log.addHandler(errors)
    log.setLevel(logging.ERROR)
    log.propagate = False
    try:
        parser = olevba.VBA_Parser(name, data=data, disable_pcode=True)
        problems: list[str] = report["problems"]
        problems.extend("a ZIP member was not opened" for _ in _unopened_members(data, parser))
        if parser.type == olevba.TYPE_OLE:
            _read(parser, "", output, problems)
        else:
            for number, sub in enumerate(parser.ole_subfiles):
                member = str(number) if parser.type == olevba.TYPE_PPT else sub.filename
                _read(sub, member, output, problems)
        problems.extend(errors.messages)
    finally:
        log.removeHandler(errors)
    return report


def main(argv: list[str]) -> int:
    source, name, modules, report_path = Path(argv[0]), argv[1], Path(argv[2]), Path(argv[3])
    with modules.open("w", encoding="utf-8") as output:
        try:
            report = read_file(source, name, output)
            status = 0
        except MemoryError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the failure of one file is reported, not raised
            message = _first_line(str(exc)).replace(str(source), name)
            report = {"encrypted": _is_encrypted(source.read_bytes()), "problems": [], "error": f"{type(exc).__name__}: {message}"}
            status = 1
    report["problems"] = report["problems"][:20]
    report_path.write_text(json.dumps(report), encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
