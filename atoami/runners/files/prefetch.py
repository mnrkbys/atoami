# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of the ``prefetch.*`` tools (docs/mcp/06-evidence-access.md「Prefetch」, ADR-0185).

The columns of the five tables, the reading of one ``.pf`` with the parser ``SccaPrefetchRunner`` uses, and the rows and the
coverage entry that one reading gives. Nothing here opens a job or a case: :mod:`atoami.runners.files.file_job`
walks the files and stores the rows. No external program runs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc import validate_each_argument
from atoami.runners.prefetch._scca_reader import ParsedPrefetch, PrefetchReadError, parse_prefetch
from atoami.runners.prefetch.scca import _VERSION_NAMES, _execution_timestamps, _RunTimeOutOfRangeError, _volumes

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

#: The catalog's names of the tools, and the name the access log and a result know the program by (no external program runs).
HEADER_TOOL = "prefetch.header"
RUNS_TOOL = "prefetch.runs"
VOLUMES_TOOL = "prefetch.volumes"
FILES_LOADED_TOOL = "prefetch.files_loaded"
DIRECTORIES_TOOL = "prefetch.directories"
TOOLS = (HEADER_TOOL, RUNS_TOOL, VOLUMES_TOOL, FILES_LOADED_TOOL, DIRECTORIES_TOOL)
TOOLS_KEY = "atoami"
DISPLAY_NAME = "atoami"

#: The statuses of one file (06章「Prefetch」).
COMPLETE = "complete"
PARTIAL = "partial"
UNREADABLE = "unreadable"

#: The columns of each table; ``source_file`` is on every row (06章「ディレクトリの入力」).
COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    HEADER_TOOL: (
        ("source_file", "text"),
        ("status", "text"),
        ("executable_name", "text"),
        ("pf_hash", "text"),
        ("size", "integer"),
        ("run_count", "integer"),
        ("version", "text"),
        ("compressed", "boolean"),
        ("incomplete_fields", "text"),
        ("errors", "text"),
        ("zero_pages", "integer"),
    ),
    RUNS_TOOL: (("source_file", "text"), ("time_kind", "text"), ("run_time", "datetime")),
    VOLUMES_TOOL: (
        ("source_file", "text"),
        ("volume_index", "integer"),
        ("serial", "text"),
        ("device_path", "text"),
        ("created", "datetime"),
        ("directory_count", "integer"),
    ),
    FILES_LOADED_TOOL: (("source_file", "text"), ("index", "integer"), ("path", "text")),
    DIRECTORIES_TOOL: (("source_file", "text"), ("volume_index", "integer"), ("serial", "text"), ("path", "text")),
}


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run: the tool must be one of these, and it takes no argument."""
    validate_each_argument({name: {} for name in TOOLS}, tool, args)


@dataclass
class PrefetchFile:
    """One ``.pf`` as read: what its status is and, when it could be read at all, what the five tables hold."""

    status: str
    errors: list[str] = field(default_factory=list)
    incomplete_fields: list[str] = field(default_factory=list)
    #: ``None`` when no decompressed content was reached (the file is unreadable).
    zero_pages: int | None = None
    parsed: ParsedPrefetch | None = None
    run_times: list[tuple[str, str]] = field(default_factory=list)
    volumes: list[dict[str, object]] = field(default_factory=list)


#: The most a ``.pf`` may be, compressed or not: the 64 MiB the MAM header may declare (docs/design/10-normalized-schema.md「SccaPrefetchRunner」). A real file is under a megabyte.
MAX_FILE_BYTES = 64 * 1024 * 1024

#: What a ``.pf`` starts with: ``MAM`` and a version byte for a compressed one, ``SCCA`` after a version word for the other.
_HEAD_BYTES = 8


def read_prefetch_file(path: Path) -> PrefetchFile:
    """Read the ``.pf`` at ``path`` with a bound and a look at its first bytes before the rest is taken into memory.

    A file larger than :data:`MAX_FILE_BYTES`, or one that starts like neither a compressed nor a plain ``.pf``, is ``unreadable`` without being
    read further: a direct request can name anything the artifact holds, and a ``memory_dir``'s image must not be read whole to say it is no ``.pf``.
    """
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        return PrefetchFile(UNREADABLE, errors=[f"PrefetchReadError: the file is {size} bytes, over the {MAX_FILE_BYTES} a Prefetch file may be"])
    with path.open("rb") as handle:
        head = handle.read(_HEAD_BYTES)
        if not (head[:3] == b"MAM" or head[4:8] == b"SCCA"):
            return PrefetchFile(UNREADABLE, errors=["PrefetchReadError: the file starts like neither a compressed nor a plain Prefetch file"])
        return read_prefetch(head + handle.read(MAX_FILE_BYTES - _HEAD_BYTES))


def read_prefetch(data: bytes) -> PrefetchFile:
    """Read one ``.pf`` the way ``SccaPrefetchRunner`` does; a file that does not reach the row minimum is ``unreadable``, with the reason as its error."""
    try:
        parsed = parse_prefetch(data)
        run_times = _execution_timestamps(parsed)
        volumes = _volumes(parsed)
    except (PrefetchReadError, _RunTimeOutOfRangeError) as exc:
        return PrefetchFile(UNREADABLE, errors=[f"{type(exc).__name__}: {exc}"])
    return PrefetchFile(
        PARTIAL if parsed.incomplete else COMPLETE,
        errors=list(parsed.errors),
        incomplete_fields=sorted(parsed.incomplete),
        zero_pages=parsed.zero_pages,
        parsed=parsed,
        run_times=run_times,
        volumes=volumes,
    )


def has_problem(file: PrefetchFile) -> bool:
    """A file is a problem when it is not complete or holds a page of zeros (06章「結果の網羅性」)."""
    return file.status != COMPLETE or bool(file.zero_pages)


def coverage_entry(source_file: str, file: PrefetchFile) -> dict[str, Any]:
    """The part of a file's ``coverage.files[]`` entry that this tool knows (the driver adds ``rows``)."""
    return {
        "source_file": source_file,
        "status": file.status,
        "incomplete_fields": file.incomplete_fields,
        "errors": file.errors,
        "zero_pages": file.zero_pages,
    }


def summary_counts(statuses: list[tuple[str, int | None]]) -> dict[str, int]:
    """The ``coverage.summary`` counts of this tool: files by status, and the files with a zero page, from each file's (status, zero_pages)."""
    return {
        COMPLETE: sum(1 for status, _ in statuses if status == COMPLETE),
        PARTIAL: sum(1 for status, _ in statuses if status == PARTIAL),
        UNREADABLE: sum(1 for status, _ in statuses if status == UNREADABLE),
        "with_zero_pages": sum(1 for _, zero in statuses if zero),
    }


def _header(source_file: str, file: PrefetchFile) -> dict[str, Any]:
    parsed = file.parsed
    row: dict[str, Any] = {
        "source_file": source_file,
        "status": file.status,
        "incomplete_fields": json.dumps(file.incomplete_fields) if parsed is not None else None,
        "errors": "; ".join(file.errors),
        "zero_pages": file.zero_pages,
    }
    if parsed is not None:
        row.update(
            executable_name=parsed.executable_name,
            pf_hash=format(parsed.path_hash, "X"),
            size=parsed.file_size,
            run_count=parsed.run_count,
            version=_VERSION_NAMES.get(parsed.version),
            compressed=parsed.compressed,
        )
    return row


def _runs(source_file: str, file: PrefetchFile) -> Iterator[dict[str, Any]]:
    for timestamp, kind in file.run_times:
        yield {"source_file": source_file, "time_kind": kind, "run_time": timestamp}


def _volume_rows(source_file: str, file: PrefetchFile) -> Iterator[dict[str, Any]]:
    assert file.parsed is not None  # noqa: S101 -- rows are asked of a file that was read
    for index, (volume, info) in enumerate(zip(file.volumes, file.parsed.volumes, strict=True)):
        yield {
            "source_file": source_file,
            "volume_index": index,
            "serial": volume["serial"],
            "device_path": volume["name"],
            "created": volume["created"],
            "directory_count": len(info.directories),
        }


def _files_loaded(source_file: str, file: PrefetchFile) -> Iterator[dict[str, Any]]:
    assert file.parsed is not None  # noqa: S101 -- rows are asked of a file that was read
    for index, path in enumerate(file.parsed.filenames):
        yield {"source_file": source_file, "index": index, "path": path}


def _directories(source_file: str, file: PrefetchFile) -> Iterator[dict[str, Any]]:
    assert file.parsed is not None  # noqa: S101 -- rows are asked of a file that was read
    for index, volume in enumerate(file.parsed.volumes):
        for path in volume.directories:
            yield {"source_file": source_file, "volume_index": index, "serial": format(volume.serial_number, "X"), "path": path}


_ROWS: dict[str, Callable[[str, PrefetchFile], Iterator[dict[str, Any]]]] = {
    RUNS_TOOL: _runs,
    VOLUMES_TOOL: _volume_rows,
    FILES_LOADED_TOOL: _files_loaded,
    DIRECTORIES_TOOL: _directories,
}


def records(tool: str, source_file: str, file: PrefetchFile) -> Iterator[dict[str, Any]]:
    """The records of ``tool`` for one file, each of the values of its columns; an unreadable file has none, except its header row."""
    if tool == HEADER_TOOL:
        yield _header(source_file, file)
    elif file.parsed is not None:
        yield from _ROWS[tool](source_file, file)
