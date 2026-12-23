# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``speakeasy.emulate`` (docs/mcp/06-evidence-access.md, section "Emulation", ADR-0200).

The argument table, the columns, the argv of ``speakeasy`` and the conversion of its report into rows: one row is one event of one
run, and a run that ended on an error has one more row, ``run_error``. Nothing here opens a job, a case or a process:
:mod:`atoami.runners.files.speakeasy_job` runs the command and stores the rows.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.memory.adhoc import AdhocParamError, ArgSpec, validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: The catalog's name of the tool, and the key ``tools.yaml`` and the access log know it by.
TOOL: Final = "speakeasy.emulate"
TOOLS_KEY: Final = "speakeasy"
DISPLAY_NAME: Final = "speakeasy"

#: The arguments, as the table of 06章 lists them. ``format`` is ``pe`` when left out.
ARGS: Final[dict[str, ArgSpec]] = {
    "format": ArgSpec("enum", choices=("pe", "shellcode")),
    "arch": ArgSpec("enum", choices=("x86", "x64")),
    "offset": ArgSpec("integer"),
    "entry_point": ArgSpec("integer", maximum=0xFFFFFFFF),
}

#: The columns of a row (``details``, the event's other fields, is the row's own object, which every result has).
COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("run", "integer"),
    ("run_type", "text"),
    ("tick", "integer"),
    ("tid", "integer"),
    ("pid", "integer"),
    ("pc", "address"),
    ("event", "text"),
    ("api_name", "text"),
    ("args", "text"),
    ("return_value", "address"),
    ("return_address", "address"),
    ("calls", "integer"),
    ("server", "text"),
    ("port", "integer"),
    ("proto", "text"),
    ("traffic_type", "text"),
    ("path", "text"),
)

#: What the report says of an error that ended a run, kept in the ``run_error`` row's ``details``: the kind, the place and the region,
#: and not the registers and the stack, which are large and add nothing a reader of the events needs.
_ERROR_FIELDS: Final = ("type", "pc", "address", "instruction", "address_region", "context_summary", "interrupt_num")

_UINT64_LIMIT: Final = 2**64
_INT64_LIMIT: Final = 2**63
_E_SCHEMA_MISMATCH: Final = "E_SCHEMA_MISMATCH"
_ARCH: Final = "arch"
_ENTRY_POINT: Final = "entry_point"


class OffsetPastFileError(AdhocParamError):
    """``offset`` is not inside the file: the refusal names the file's size."""

    def __init__(self, message: str, file_size: int) -> None:
        super().__init__("offset", message)
        self.details = {"file_size": file_size}


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run, as :class:`AdhocParamError` naming the offending argument."""
    _, checked = validate_each_argument({TOOL: ARGS}, tool, args)
    shellcode = checked.get("format", "pe") == "shellcode"
    if shellcode and "arch" not in checked:
        msg = "format shellcode needs the argument 'arch' (x86 or x64): the file holds no header that says it"
        raise AdhocParamError(_ARCH, msg)
    if not shellcode:
        for name in ("arch", "offset"):
            if name in checked:
                msg = f"{name!r} is for format shellcode; a PE says its own architecture and starts at its entry point"
                raise AdhocParamError(name, msg)
    elif "entry_point" in checked:
        msg = "'entry_point' is for format pe; give offset to say where a shellcode starts"
        raise AdhocParamError(_ENTRY_POINT, msg)


def check_offset(args: dict[str, Any], file_size: int) -> None:
    """Refuse a shellcode whose ``offset`` is not inside the file (a start at the end would emulate nothing)."""
    offset = int(args.get("offset", 0))
    if args.get("format", "pe") == "shellcode" and offset >= file_size:
        msg = f"offset {offset} is not inside the file, which is {file_size} bytes; start the shellcode inside it, or carve it out first with carve.range"
        raise OffsetPastFileError(msg, file_size)


def build_command(  # noqa: PLR0913 -- the tool, the file, the request's arguments, the two files it writes and the emulation's bound
    *,
    speakeasy_path: Path,
    target: Path,
    args: dict[str, Any],
    report: str,
    emulation_seconds: int,
    derivation: bool = False,
    dropped_files: str | None = None,
) -> list[str]:
    """The argv of ``speakeasy``: the file, the report and the fixed switches; nothing of the guest's configuration is offered (ADR-0200).

    ``--no-auto-mount`` keeps the guest from seeing the files beside the input, ``--no-mp`` keeps the emulator in this process so
    that a cancel and the memory limit reach it. An analysis does not use the contents of memory, so none is asked for; a derivation
    keeps the contents of dynamic code, which it registers.
    """
    command = [
        str(speakeasy_path),
        "-t",
        str(target),
        "-o",
        report,
        "--no-auto-mount",
        "--no-mp",
        "--limits-total-time",
        str(emulation_seconds),
        "--no-memory-strings",
        "--no-memory-final-contents",
    ]
    if not derivation:
        command.append("--no-memory-dynamic-code-contents")
    if args.get("format", "pe") == "shellcode":
        command += ["--raw", "--arch", str(args["arch"]), "--raw-offset", str(int(args.get("offset", 0)))]
    if "entry_point" in args:
        command += ["--entry-point", str(int(args["entry_point"]))]
    if derivation and dropped_files is not None:
        command += ["--dropped-files-path", dropped_files]
    return command


def tool_version(output: str) -> str | None:
    """The version in ``speakeasy --version``'s output (``speakeasy 2.1.0``), or ``None`` when it is not there."""
    words = output.split()
    return words[-1] if words else None


def _mismatch(detail: str) -> ValueError:
    return ValueError(f"{_E_SCHEMA_MISMATCH}: {TOOL}: {detail}")


def _integer(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and -_INT64_LIMIT <= value < _INT64_LIMIT else None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _address(value: object) -> str | None:
    """An address as ``0x`` and 16 hexadecimal digits, from the report's ``0x…`` text (or a number); ``None`` for anything else."""
    number: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and value[:2].lower() == "0x":
        try:
            number = int(value, 16)
        except ValueError:
            number = None
    return f"0x{number:016x}" if number is not None and 0 <= number < _UINT64_LIMIT else None


def _arguments(args: object) -> str | None:
    """The call's arguments as a JSON array of ``{name, type, display}`` (the value itself is what ``display`` shows)."""
    if not isinstance(args, list):
        return None
    shown = [
        {"name": item.get("name"), "type": item.get("type"), "display": item.get("display", item.get("value"))}
        for item in args
        if isinstance(item, dict)
    ]
    return json.dumps(shown, ensure_ascii=False)


_SHOWN_AS_COLUMNS: Final = frozenset(
    {"pos", "event", "api_name", "args", "return_value", "return_address", "calls", "server", "port", "proto", "path"}
)


def _event_row(run: int, run_type: str | None, event: dict[str, Any]) -> dict[str, Any]:
    found = event.get("pos")
    position: dict[str, Any] = found if isinstance(found, dict) else {}
    kind = _text(event.get("event"))
    row: dict[str, Any] = {
        "run": run,
        "run_type": run_type,
        "tick": _integer(position.get("tick")),
        "tid": _integer(position.get("tid")),
        "pid": _integer(position.get("pid")),
        "pc": _address(position.get("pc")),
        "event": kind,
        "api_name": _text(event.get("api_name")),
        "args": _arguments(event.get("args")),
        "return_value": _address(event.get("return_value")),
        "return_address": _address(event.get("return_address")),
        "calls": _integer(event.get("calls")),
        "server": _text(event.get("server")),
        "port": _integer(event.get("port")),
        "proto": _text(event.get("proto")),
        "traffic_type": None,
        "path": _text(event.get("path")),
    }
    details = {key: value for key, value in event.items() if key not in _SHOWN_AS_COLUMNS}
    if kind == "net_traffic":
        row["traffic_type"] = _text(details.pop("type", None))
    row["details"] = details
    return row


def _error_row(run: int, run_type: str | None, record: dict[str, Any], error: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = dict.fromkeys(name for name, _ in COLUMNS)
    row |= {
        "run": run,
        "run_type": run_type,
        "tid": _integer(error.get("tid", record.get("tid"))),
        "pid": _integer(error.get("pid", record.get("pid"))),
        "pc": _address(error.get("pc")),
        "event": "run_error",
    }
    row["details"] = {key: error[key] for key in _ERROR_FIELDS if key in error}
    return row


def check_report(report: object) -> None:
    """Fail unless the report has the shape :func:`rows` reads: a list of runs, each an object with a list of events that are objects.

    Done before any row is stored, so that a report of another shape is the job's ``E_TOOL_EXEC_FAILED`` and not a mismatch found midway.
    """
    runs = report.get("runs") if isinstance(report, dict) else None
    if not isinstance(runs, list):
        msg = "the report has no list of runs"
        raise _mismatch(msg)
    for number, record in enumerate(runs):
        events = record.get("events") if isinstance(record, dict) else None
        if not isinstance(events, list):
            msg = f"run {number} has no list of events"
            raise _mismatch(msg)
        if not isinstance(record.get("type"), str) or not record["type"]:
            msg = f"run {number} has no type"
            raise _mismatch(msg)
        for index, event in enumerate(events):
            # The fields every event has and a row cannot do without: its kind and where it happened. Others, and kinds this server
            # has never seen, are allowed: they are rows too.
            if not isinstance(event, dict) or not isinstance(event.get("event"), str) or not event["event"] or not isinstance(event.get("pos"), dict):
                msg = f"event {index} of run {number} has no event kind and position"
                raise _mismatch(msg)


def row_count(report: object) -> int:
    """How many rows :func:`rows` gives for a report :func:`check_report` accepted, without making any."""
    runs = report.get("runs", []) if isinstance(report, dict) else []
    return sum(len(record["events"]) + (1 if record.get("error") and isinstance(record["error"], dict) else 0) for record in runs)


def rows(report: object) -> Iterator[dict[str, Any]]:
    """The rows of the report: the events of each run in the report's order, then the run's ``run_error`` row when it ended on an error."""
    runs = report.get("runs") if isinstance(report, dict) else None
    if not isinstance(runs, list):
        msg = "the report has no list of runs"
        raise _mismatch(msg)
    for number, record in enumerate(runs):
        events = record.get("events") if isinstance(record, dict) else None
        if not isinstance(record, dict) or not isinstance(events, list):
            msg = f"run {number} has no list of events"
            raise _mismatch(msg)
        run_type = _text(record.get("type"))
        for event in events:
            if not isinstance(event, dict):
                msg = f"run {number} holds an event that is not an object"
                raise _mismatch(msg)
            yield _event_row(number, run_type, event)
        error = record.get("error")
        if isinstance(error, dict) and error:
            yield _error_row(number, run_type, record, error)


#: The columns of a derivation's row: one row per item (a snapshot of dynamic code or a file the sample wrote), whether it was written or not.
DERIVATION_COLUMNS: Final[tuple[tuple[str, str], ...]] = (
    ("source", "text"),
    ("run", "integer"),
    ("region", "address"),
    ("snapshot", "integer"),
    ("tick", "integer"),
    ("limit_reached", "boolean"),
    ("size", "integer"),
    ("sha256", "text"),
    ("file_output", "text"),
    ("guest_path", "text"),
    ("emulated_response", "text"),
)
