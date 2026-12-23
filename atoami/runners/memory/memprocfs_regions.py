# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``memprocfs.vad_dump`` and ``memprocfs.pe_headers`` (docs/mcp/06-evidence-access.md「MemProcFSによる領域のダンプとPEヘッダー」, ADR-0218).

The argument tables, the driver's ``vad-dump`` and ``pe-headers`` argv and the conversion of what the driver prints into rows. The reading of the
process memory is the driver's business (:mod:`atoami.runners.memory.memprocfs_driver.driver`): nothing here opens a case, a job or a process.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.memory.adhoc import DUMP_PLUGINS, PLUGINS, VADINFO_PLUGIN, ArgSpec, validate_dump_max_bytes, validate_each_argument
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from atoami.runners.memory.memprocfs import MemProcFSInputs

VAD_DUMP_TOOL: Final = "memprocfs.vad_dump"
PE_HEADERS_TOOL: Final = "memprocfs.pe_headers"
#: The key ``tools.yaml`` and the access log know MemProcFS by, and what a result names it.
TOOLS_KEY: Final = "memprocfs"
DISPLAY_NAME: Final = "MemProcFS"

#: The arguments are those of the Volatility tools they stand beside: ``pid`` and ``address`` of ``windows.vadinfo.VadInfo``, ``pid`` of ``pe_headers.PEHeaders``.
VAD_DUMP_ARGS: dict[str, ArgSpec] = DUMP_PLUGINS[VADINFO_PLUGIN]
PE_HEADERS_ARGS: dict[str, ArgSpec] = PLUGINS["pe_headers.PEHeaders"]

#: The columns of a row (06章): declared here because the driver prints rows of its own shape.
VAD_DUMP_COLUMNS: tuple[tuple[str, str], ...] = (
    ("pid", "integer"),
    ("process_name", "text"),
    ("region_start", "address"),
    ("region_end", "address"),
    ("protection", "text"),
    ("vad_type", "text"),
    ("file_output", "text"),
)
PE_HEADERS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("pid", "integer"),
    ("process_name", "text"),
    ("region_start", "address"),
    ("region_end", "address"),
    ("protection", "text"),
    ("vad_type", "text"),
    ("header_address", "address"),
    ("header_offset", "integer"),
    ("machine", "address"),
    ("is_dll", "boolean"),
    ("is_dotnet", "boolean"),
    ("size_of_image", "integer"),
    ("file_layout_size", "integer"),
    ("time_date_stamp", "datetime"),
    ("time_date_stamp_unix_ms", "integer"),
    ("layout", "text"),
)
_ADDRESS_COLUMNS = frozenset({"region_start", "region_end", "header_address", "machine"})


def validate_vad_dump_args(tool: object, args: object, *, max_bytes: object = None, limit: int | None = None) -> None:
    """Refuse a ``memprocfs.vad_dump`` request the table cannot run: the arguments (both required) and ``max_bytes``, as for ``windows.vadinfo.VadInfo``."""
    validate_each_argument({VAD_DUMP_TOOL: VAD_DUMP_ARGS}, tool, args)
    validate_dump_max_bytes(max_bytes, limit)


def validate_pe_headers_args(tool: object, args: object) -> None:
    """Refuse a ``memprocfs.pe_headers`` request the table cannot run: ``pid`` is required, 1 to 16 values."""
    validate_each_argument({PE_HEADERS_TOOL: PE_HEADERS_ARGS}, tool, args)


def _memprocfs_command(python_path: Path, driver_path: Path, subcommand: str, options: list[str], inputs: MemProcFSInputs) -> list[str]:
    """The interpreter, the driver script in isolated mode, its subcommand and options, and what MemProcFS reads (no forensic mode, no Elastic License)."""
    return [str(python_path), "-I", str(driver_path), subcommand, *options, "--", *inputs.scan_arguments()]


def build_vad_dump_command(  # noqa: PLR0913 -- the interpreter, the script, what MemProcFS reads, the request, the directory and the bound
    *, python_path: Path, driver_path: Path, inputs: MemProcFSInputs, args: dict[str, Any], output_dir: Path, max_bytes: int
) -> list[str]:
    """The argv of the driver's ``vad-dump``: the process, the address, the directory the file goes into and the bound it must not pass."""
    options = ["--pid", str(args["pid"]), "--address", str(args["address"]), "--output-dir", str(output_dir), "--max-bytes", str(max_bytes)]
    return _memprocfs_command(python_path, driver_path, "vad-dump", options, inputs)


def build_pe_headers_command(*, python_path: Path, driver_path: Path, inputs: MemProcFSInputs, pids: list[int], coverage_file: Path) -> list[str]:
    """The argv of the driver's ``pe-headers``: each process and the file the coverage counts are written to."""
    options = [item for pid in pids for item in ("--pid", str(pid))] + ["--coverage-file", str(coverage_file)]
    return _memprocfs_command(python_path, driver_path, "pe-headers", options, inputs)


def _mismatch(tool: str, detail: str) -> ValueError:
    return ValueError(f"{E_SCHEMA_MISMATCH}: {tool}: {detail}")


def _address(value: int) -> str:
    return f"0x{value:016x}"


def _row(tool: str, record: object, columns: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    """One row of a driver line's ``row``: every declared column, the address ones as ``0x`` and 16 lowercase hexadecimal digits."""
    if not isinstance(record, dict) or set(record) != {name for name, _kind in columns}:
        msg = "a row does not have exactly the declared columns"
        raise _mismatch(tool, msg)
    return {name: _address(record[name]) if name in _ADDRESS_COLUMNS else record[name] for name, _kind in columns}


def pe_header_rows(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """The rows of the lines the driver's ``pe-headers`` printed, one ``{"row": ...}`` object per PE header."""
    for line in lines:
        if not line.strip():
            continue
        try:
            document = json.loads(line)
        except ValueError:
            msg = "a line is not JSON"
            raise _mismatch(PE_HEADERS_TOOL, msg) from None
        if not isinstance(document, dict) or set(document) != {"row"}:
            msg = "a line is not a row"
            raise _mismatch(PE_HEADERS_TOOL, msg)
        yield _row(PE_HEADERS_TOOL, document["row"], PE_HEADERS_COLUMNS)


@dataclass(frozen=True, slots=True)
class VadDumpOutcome:
    """What the driver's ``vad-dump`` printed: the row and the page record of the file it wrote, or the size of a region it refused as too large, or nothing."""

    row: dict[str, Any] | None = None
    coverage: dict[str, Any] | None = None
    too_large: int | None = None


def vad_dump_outcome(lines: Iterable[str]) -> VadDumpOutcome:
    """The one object the driver printed: ``{"row", "coverage"}``, ``{"too_large": bytes}`` or no line at all (the process or the region was not found)."""
    documents = [line for line in lines if line.strip()]
    if not documents:
        return VadDumpOutcome()
    if len(documents) != 1:
        msg = f"{len(documents)} lines, not one"
        raise _mismatch(VAD_DUMP_TOOL, msg)
    try:
        document = json.loads(documents[0])
    except ValueError:
        msg = "the line is not JSON"
        raise _mismatch(VAD_DUMP_TOOL, msg) from None
    if isinstance(document, dict) and set(document) == {"too_large"} and isinstance(document["too_large"], int) and document["too_large"] > 0:
        return VadDumpOutcome(too_large=document["too_large"])
    if not isinstance(document, dict) or set(document) != {"row", "coverage"} or not isinstance(document["coverage"], dict):
        msg = "the line is neither a row with its page record nor a too_large"
        raise _mismatch(VAD_DUMP_TOOL, msg)
    return VadDumpOutcome(row=_row(VAD_DUMP_TOOL, document["row"], VAD_DUMP_COLUMNS), coverage=document["coverage"])
