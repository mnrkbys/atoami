# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``carve.range`` (docs/mcp/06-evidence-access.md「ファイルの範囲の切り出し」, ADR-0168).

The argument table with the check every request passes, the name and the row of the one file a job writes, and the copy
of the range. Nothing here opens a job, a case or a process: acceptance and the worker
(:mod:`atoami.runners.memory.adhoc_worker`) build on these parts. The tool runs no external program, so it has no
timeout; its work is ``length`` bytes.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

from atoami.core.integrity import UnreadableInputError
from atoami.runners.memory.adhoc import AdhocJobFailure, AdhocParamError, ArgSpec, validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import BinaryIO

#: The catalog's name of the tool, and the name the access log and the job's records know the program by (there is no external tool).
TOOL = "carve.range"
TOOLS_KEY = "atoami"
DISPLAY_NAME = "atoami"

#: The largest ``offset`` or ``length`` a request may name; far above any file, below what a signed 64-bit size can hold.
MAX_VALUE = 2**63 - 1

#: The arguments of ``carve.range``, as the table of 06章「ファイルの範囲の切り出し」lists them.
ARGS: dict[str, ArgSpec] = {
    "offset": ArgSpec("integer", required=True, minimum=0, maximum=MAX_VALUE),
    "length": ArgSpec("integer", required=True, minimum=1, maximum=MAX_VALUE),
}

#: The columns of the one row of a job: the range it wrote and what it wrote.
COLUMNS: tuple[tuple[str, str], ...] = (
    ("offset", "integer"),
    ("length", "integer"),
    ("sha256", "text"),
    ("file_output", "text"),
)

#: How much of the input a job reads between two looks at the cancel request.
CHUNK_BYTES = 1024 * 1024

_TOOL_FIELD = "tool"
_MAX_BYTES_FIELD = "max_bytes"
_LENGTH_FIELD = "length"
_E_EVIDENCE_UNREADABLE = "E_EVIDENCE_UNREADABLE"


def validate_args(tool: object, args: object, *, max_bytes: object = None, limit: int | None = None) -> tuple[int, int]:
    """Refuse a request the table cannot run; returns its ``offset`` and ``length``.

    ``limit`` is ``mcp.adhoc.carve.max_bytes``: a ``max_bytes`` above it is refused, one below it lowers the job's bound, and
    a ``length`` over the bound that results is refused here, because what the job writes is known when it is accepted.
    """
    if tool != TOOL:
        msg = f"{tool!r} is not a tool that carves a range"
        raise AdhocParamError(_TOOL_FIELD, msg)
    _, arguments = validate_each_argument({TOOL: ARGS}, tool, args)
    if max_bytes is not None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
            msg = "max_bytes must be an integer of at least 1"
            raise AdhocParamError(_MAX_BYTES_FIELD, msg)
        if limit is not None and max_bytes > limit:
            msg = f"max_bytes must be at most {limit}, the most the server lets one carve write"
            raise AdhocParamError(_MAX_BYTES_FIELD, msg)
    bound = max_bytes if isinstance(max_bytes, int) else limit
    if bound is not None and arguments[_LENGTH_FIELD] > bound:
        msg = f"length {arguments[_LENGTH_FIELD]} is over max_bytes {bound}, the most this job may write"
        raise AdhocParamError(_LENGTH_FIELD, msg)
    return arguments["offset"], arguments[_LENGTH_FIELD]


def output_name(offset: int, length: int) -> str:
    """The name of the file a job writes. It never uses the input's name, which is a string that came from evidence."""
    return f"carve.{offset}.{length}.bin"


def row(offset: int, length: int, sha256: str) -> dict[str, Any]:
    """The one row of a job (06章「ジョブの実行」4)."""
    return {"offset": offset, "length": length, "sha256": sha256, "file_output": output_name(offset, length)}


def _unreadable(source: Path, exc: OSError) -> UnreadableInputError:
    return UnreadableInputError(source, str(exc.strerror or exc))


def _open_at(source: Path, offset: int) -> BinaryIO:
    """Open the input at ``offset``; what the OS refuses of the input is :class:`UnreadableInputError`, and nothing else is."""
    try:
        reader = source.open("rb")
    except OSError as exc:
        raise _unreadable(source, exc) from exc
    try:
        reader.seek(offset)
    except OSError as exc:
        reader.close()
        raise _unreadable(source, exc) from exc
    return reader


def _read(reader: BinaryIO, source: Path, size: int) -> bytes:
    try:
        return reader.read(size)
    except OSError as exc:
        raise _unreadable(source, exc) from exc


def copy_range(source: Path, destination: Path, *, offset: int, length: int, check_canceled: Callable[[str], None]) -> str:
    """Copy ``length`` bytes at ``offset`` of ``source`` into ``destination`` and return the sha256 of what was written.

    A failure of the input's own open, seek or read is :class:`~atoami.core.integrity.UnreadableInputError`; one of the
    destination (a full disk, a refused write) stays what the OS raised, so that it is not mistaken for a property of the evidence.
    A source that gives fewer bytes than asked for ends the job with ``E_EVIDENCE_UNREADABLE``: the range was inside the file
    when the job was accepted, so the file is no longer what it was. ``check_canceled`` is told what the next step is and
    raises the job's cancellation failure when a stop was requested; it is asked before every chunk, so a long copy stops.
    """
    digest = hashlib.sha256()
    remaining = length
    reader = _open_at(source, offset)
    with reader, destination.open("wb") as writer:
        while remaining:
            check_canceled("the next part of the range was copied")
            chunk = _read(reader, source, min(CHUNK_BYTES, remaining))
            if not chunk:
                msg = f"the file gave {length - remaining} of the {length} bytes at offset {offset}; it is shorter than when the job was accepted"
                raise AdhocJobFailure(_E_EVIDENCE_UNREADABLE, msg)
            writer.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest()
