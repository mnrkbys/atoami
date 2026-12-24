# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of an ad-hoc Volatility run (docs/mcp/06-evidence-access.md「Volatilityのアドホック実行」, ADR-0084).

The allowlist with the check every request passes, the argv of one run, the strings file that stands in for
``string_mappings.StringMappings``' URI argument, and the conversion of a plugin's ``typedjsonl`` output by the column
rules of docs/design/10-normalized-schema.md 10.1 without a catalog entry. Nothing here opens a case, a job, or
a process: ``start_adhoc_analysis``, the worker, and ``get_adhoc_result`` build on these parts.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

from atoami.core.integrity import sha256_of_file
from atoami.runners.memory.catalog.model import EXCLUDED_COLUMN, DeclaredColumn, convert_columns
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH, _fill_columns
from atoami.runners.memory.volatility import build_volatility_command

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
    from pathlib import Path

    from atoami.runners.memory.inputs import MemoryInputs

#: A request the allowlist cannot run, mapped to MCP as ``E_ADHOC_PARAM_INVALID`` by the tool layer (06章).
E_ADHOC_PARAM_INVALID = "E_ADHOC_PARAM_INVALID"

#: The largest number of ``strings`` entries the table gives (06章「対象とするプラグインと引数」).
MAX_STRINGS = 10000

#: How many entries each array argument may carry, and how long a string may be. The arrays travel on the
#: command line, so together these keep the argv under the OS limit (about 32,767 characters on Windows) and an
#: accepted job from failing to start; ``strings`` goes through a file but is echoed whole by the logs and results.
MAX_PIDS = 256

#: How many processes one ``pe_headers.PEHeaders`` run may scan (06章「対象とするプラグインと引数」).
MAX_PE_HEADERS_PIDS = 16

#: The ranges of the integers: a process ID is a 32-bit value, every other integer fits 64 bits (06章「対象とするプラグインと引数」).
MAX_PID_VALUE = 2**32 - 1
MAX_INTEGER_VALUE = 2**64 - 1

#: The file in the job directory the worker writes a ``strings`` argument to, which ``--strings-file`` then names.
STRINGS_FILENAME = "strings.jsonl"

#: The plugins that write the coverage of their result to a file the worker names, and that file in the job directory (``--coverage-file``;
#: never a request's argument). ``pe_headers.PEHeaders`` is the only one (docs/mcp/06-evidence-access.md, ADR-0212).
COVERAGE_FILE_PLUGINS = frozenset({"pe_headers.PEHeaders"})
COVERAGE_FILENAME = "pe_coverage.json"

#: The largest ``file_offset`` of a ``strings`` entry: the stored offsets are signed 64-bit (docs/design/10-normalized-schema.md 10.10).
MAX_FILE_OFFSET = 2**63 - 1
MAX_ADDRESSES = 256
MAX_SYMBOLS = 64
MAX_SYMBOL_BYTES = 256
MAX_MODULE_BYTES = 256
MAX_STRINGS_ENTRY_BYTES = 1024

#: The longest ``filter`` of ``windows.dumpfiles.DumpFiles`` in bytes (it travels on the command line).
MAX_FILTER_BYTES = 1024

#: The longest ``key`` of ``windows.registry.printkey.PrintKey`` in bytes (06章「対象とするプラグインと引数」).
MAX_REGISTRY_KEY_BYTES = 1024

#: The plugin that reads registry keys out of memory; ``recurse`` needs a ``key`` or an ``offset`` (ADR-0185).
PRINTKEY_PLUGIN = "windows.registry.printkey.PrintKey"

#: The longest command line one run may have, in UTF-16 code units -- what ``CreateProcessW`` counts, so a character
#: outside the Basic Multilingual Plane costs two -- and as Windows writes it (``list2cmdline``: a quote or a backslash
#: before one is escaped, so a value costs more than its length). Windows stops at 32,767; the margin is for what the
#: count cannot see. The bounds above keep each argument small, but only the whole line decides whether the
#: process starts, and a request inside every bound can still pass it (integers have no length of their own).
MAX_COMMAND_LINE_CHARS = 32_000


class AdhocParamError(ValueError):
    """A request the ad-hoc allowlist refuses, carrying the argument the refusal is about (06章)."""

    def __init__(self, field: str, message: str) -> None:
        # The text carries the code for callers that classify a failure by the front of its message (the worker);
        # ``reason`` is the same without it, for an MCP error whose ``error_code`` is a field of its own.
        super().__init__(f"{E_ADHOC_PARAM_INVALID}: {message}")
        self.field = field
        self.reason = message


@dataclass(frozen=True, slots=True)
class ArgSpec:
    """One argument of :data:`PLUGINS`: its kind and the limits the table gives it."""

    kind: str
    required: bool = False
    choices: tuple[str, ...] = ()
    #: Integer bounds; the table makes every integer non-negative unless it says stricter (「pid 等の整数は非負」).
    minimum: int | None = 0
    maximum: int | None = None
    #: The longest string in bytes: the value itself, an element of a string array, or a ``strings`` entry's string.
    max_bytes: int | None = None
    #: The most entries an array may carry; every array carries at least one.
    max_items: int | None = None


#: The arguments a plugin may take, exactly as the table of docs/mcp/06-evidence-access.md「対象とするプラグインと引数」
#: lists them. Anything outside it is refused; a test of AHM-001 checks this table against Volatility's
#: ``get_requirements()``. ``strings`` is not a Volatility argument: the worker writes it to a file and passes it
#: as ``strings_file`` (URI arguments are never exposed, so that none of them can read outside the evidence).
PLUGINS: dict[str, dict[str, ArgSpec]] = {
    "windows.memmap.Memmap": {"pid": ArgSpec("integer", required=True, maximum=MAX_PID_VALUE)},
    "windows.pe_symbols.PESymbols": {
        "source": ArgSpec("enum", required=True, choices=("kernel", "processes")),
        "module": ArgSpec("string", required=True, max_bytes=MAX_MODULE_BYTES),
        "symbols": ArgSpec("string_array", max_items=MAX_SYMBOLS, max_bytes=MAX_SYMBOL_BYTES),
        "addresses": ArgSpec("integer_array", max_items=MAX_ADDRESSES, maximum=MAX_INTEGER_VALUE),
    },
    "string_mappings.StringMappings": {
        "strings": ArgSpec("strings", required=True, max_items=MAX_STRINGS, max_bytes=MAX_STRINGS_ENTRY_BYTES),
        "pid": ArgSpec("integer_array", max_items=MAX_PIDS, maximum=MAX_PID_VALUE),
    },
    "windows.vadregexscan.VadRegExScan": {
        "pattern": ArgSpec("string", required=True, max_bytes=1024),
        "pid": ArgSpec("integer_array", max_items=MAX_PIDS, maximum=MAX_PID_VALUE),
        "maxsize": ArgSpec("integer", minimum=1, maximum=4096),
    },
    "windows.vadyarascan.VadYaraScan": {
        "yara_string": ArgSpec("yara", required=True, max_bytes=4096),
        "pid": ArgSpec("integer_array", max_items=MAX_PIDS, maximum=MAX_PID_VALUE),
        "insensitive": ArgSpec("boolean"),
        "wide": ArgSpec("boolean"),
    },
    "windows.mftscan.ADS": {},
    "windows.mftscan.MFTScan": {},
    "windows.mftscan.ResidentData": {},
    # A plugin of this project (volatility_plugins/pe_headers.py); a scan of every process is not offered, so ``pid`` is required.
    "pe_headers.PEHeaders": {"pid": ArgSpec("integer_array", required=True, max_items=MAX_PE_HEADERS_PIDS, maximum=MAX_PID_VALUE)},
    # Without ``key`` or ``offset`` it lists the roots of the hives, which the analysis capability already stores (ADR-0185).
    PRINTKEY_PLUGIN: {
        "key": ArgSpec("string", max_bytes=MAX_REGISTRY_KEY_BYTES),
        "offset": ArgSpec("integer", maximum=MAX_INTEGER_VALUE),
        "recurse": ArgSpec("boolean"),
    },
}

#: The plugins of ``start_adhoc_derivation`` and their arguments, as the table of docs/mcp/06-evidence-access.md
#: 「Volatilityによるファイルのダンプ」 lists them. Each plugin writes files, so each needs a narrowing the
#: cross-argument rules of :func:`validate_dump_args` check; ``windows.memmap.Memmap`` gets ``--dump`` from the
#: builder and never from the request, and the output directory (``-o``) is the worker's.
DUMP_PLUGINS: dict[str, dict[str, ArgSpec]] = {
    "windows.dumpfiles.DumpFiles": {
        "pid": ArgSpec("integer", maximum=MAX_PID_VALUE),
        "virtaddr": ArgSpec("integer_array", max_items=MAX_ADDRESSES, maximum=MAX_INTEGER_VALUE),
        "physaddr": ArgSpec("integer_array", max_items=MAX_ADDRESSES, maximum=MAX_INTEGER_VALUE),
        "filter": ArgSpec("string", max_bytes=MAX_FILTER_BYTES),
        "ignore_case": ArgSpec("boolean"),
    },
    "windows.pedump.PEDump": {
        "base": ArgSpec("integer", required=True, maximum=MAX_INTEGER_VALUE),
        "pid": ArgSpec("integer_array", max_items=MAX_PIDS, maximum=MAX_PID_VALUE),
        "kernel_module": ArgSpec("boolean"),
    },
    "windows.memmap.Memmap": {"pid": ArgSpec("integer", required=True, maximum=MAX_PID_VALUE)},
    # One region of one process: ``address`` picks the region, since ``--dump`` without it writes every region.
    "windows.vadinfo.VadInfo": {
        "pid": ArgSpec("integer", required=True, maximum=MAX_PID_VALUE),
        "address": ArgSpec("integer", required=True, maximum=MAX_INTEGER_VALUE),
    },
}

#: The option ``windows.memmap.Memmap`` needs to write the memory at all; it is not an argument of the request.
DUMPFILES_PLUGIN = "windows.dumpfiles.DumpFiles"
#: Volatility's console level for ``-v`` repeated this many times is its ``LOGLEVEL_VVV`` (7): the detail messages ``windows.dumpfiles`` writes
#: when it cannot read a file object at a given address, or finds no file on disk or no cache there (``-vv`` shows only its debug lines).
DUMPFILES_DETAIL_VERBOSITY = 5
#: ``-vv``: Volatility's debug level, where a dump plugin writes why it could not write a target and which file it stored.
DEBUG_VERBOSITY = 2
MEMMAP_PLUGIN = "windows.memmap.Memmap"

#: The region dump; it too gets ``--dump`` from the builder and, besides, ``--maxsize=0``.
VADINFO_PLUGIN = "windows.vadinfo.VadInfo"

#: A YARA value may hold no line break in any format.
_NO_LINE_BREAK = re.compile(r"[\n\r]")

#: The characters the body of a hex-string YARA value may hold between ``{`` and ``}`` (06章「yara_string」).
_YARA_HEX_BODY = re.compile(r"[0-9a-fA-F? \t\[\]\-()|~]*")

#: A regex YARA value with its closing ``/`` and the ``i`` / ``s`` flags that may follow it.
_YARA_REGEX = re.compile(r"/(.*)/([is]{0,2})")

#: An unescaped ``/`` inside the body of a regex YARA value: one that an even number of backslashes precedes, since
#: a pair of backslashes escapes itself and leaves the slash open.
_YARA_UNESCAPED_SLASH = re.compile(r"(?:^|[^\\])(?:\\\\)*/")

#: The arguments of a plugin of which exactly one has to be given (06章「対象とするプラグインと引数」).
_EXACTLY_ONE: dict[str, tuple[str, ...]] = {"windows.pe_symbols.PESymbols": ("symbols", "addresses")}

#: The fields a refusal outside an argument of the request names.
_TOOL_FIELD = "tool"
_ARGS_FIELD = "args"
_SYMBOLS_FIELD = "symbols"
_PID_FIELD = "pid"
_KERNEL_MODULE_FIELD = "kernel_module"
_IGNORE_CASE_FIELD = "ignore_case"
_MAX_BYTES_FIELD = "max_bytes"
_KEY_FIELD = "key"
_RECURSE_FIELD = "recurse"


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the allowlist cannot run, as :class:`AdhocParamError` naming the offending ``field``.

    A request that passes carries only allowed arguments with usable values; what it means for the plugin is the
    plugin's own problem.
    """
    name, arguments = validate_each_argument(PLUGINS, tool, args)
    _validate_exactly_one(name, arguments)
    if name == PRINTKEY_PLUGIN:
        _validate_printkey(name, arguments)


def validate_dump_args(tool: object, args: object, *, max_bytes: object = None, limit: int | None = None) -> None:
    """Refuse a ``start_adhoc_derivation`` request the table cannot run: the arguments, the narrowing each plugin needs, ``max_bytes``.

    ``limit`` is ``mcp.adhoc.memory.dump_max_bytes``; a ``max_bytes`` above it is refused, one below it lowers the job's bound.
    """
    name, arguments = validate_each_argument(DUMP_PLUGINS, tool, args)
    _validate_dump_narrowing(name, arguments)
    validate_dump_max_bytes(max_bytes, limit)


def validate_dump_max_bytes(max_bytes: object, limit: int | None) -> None:
    """Refuse a ``max_bytes`` that is not an integer of at least 1 or is above ``limit`` (``None`` for no ``max_bytes`` is accepted)."""
    if max_bytes is None:
        return
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        msg = "max_bytes must be an integer of at least 1"
        raise AdhocParamError(_MAX_BYTES_FIELD, msg)
    if limit is not None and max_bytes > limit:
        msg = f"max_bytes must be at most {limit}, the most the server lets one dump write"
        raise AdhocParamError(_MAX_BYTES_FIELD, msg)


def validate_each_argument(table: Mapping[str, Mapping[str, ArgSpec]], tool: object, args: object) -> tuple[str, dict[str, Any]]:
    """The check every table shares: a known tool, an object of known arguments, the required ones, each value of its kind.

    Returns the tool and its arguments (an empty object for none), as checked."""
    if not isinstance(tool, str) or tool not in table:
        msg = f"{tool!r} is not a plugin of the ad-hoc allowlist"
        raise AdhocParamError(_TOOL_FIELD, msg)
    if args is None:
        args = {}
    if not isinstance(args, dict):
        msg = "args must be an object of argument names and values"
        raise AdhocParamError(_ARGS_FIELD, msg)
    specs = table[tool]
    for name in args:
        if name not in specs:
            msg = f"{name!r} is not an argument of {tool}"
            raise AdhocParamError(str(name), msg)
    for name, spec in specs.items():
        if spec.required and name not in args:
            msg = f"{tool} needs the argument {name!r}"
            raise AdhocParamError(name, msg)
    for name, value in args.items():
        _KIND_CHECKS[specs[name].kind](name, specs[name], value)
    return tool, args


def _validate_dump_narrowing(tool: str, args: Mapping[str, Any]) -> None:
    """The narrowing each dump plugin needs, so that no request asks for everything (06章「対象とするプラグインと引数」)."""
    if tool == "windows.dumpfiles.DumpFiles":
        _validate_dumpfiles_narrowing(tool, args)
    elif tool == "windows.pedump.PEDump":
        _validate_pedump_narrowing(tool, args)


def _validate_dumpfiles_narrowing(tool: str, args: Mapping[str, Any]) -> None:
    if not {"pid", "virtaddr", "physaddr", "filter"} & set(args):
        msg = f"{tool} needs at least one of pid, virtaddr, physaddr and filter"
        raise AdhocParamError(_ARGS_FIELD, msg)
    for address in ("virtaddr", "physaddr"):
        if address not in args:
            continue
        for other in ("filter", "pid"):
            if other in args:
                msg = f"{other} cannot be combined with {address}: the plugin reads {other} as a narrowing of its own, not of the address"
                raise AdhocParamError(other, msg)
    if "ignore_case" in args and "filter" not in args:
        msg = "ignore_case applies to filter and needs it"
        raise AdhocParamError(_IGNORE_CASE_FIELD, msg)


def _validate_pedump_narrowing(tool: str, args: Mapping[str, Any]) -> None:
    if len({"pid", "kernel_module"} & set(args)) != 1:
        msg = f"{tool} takes exactly one of pid and kernel_module"
        raise AdhocParamError(_PID_FIELD, msg)
    if args.get("kernel_module", True) is not True:
        msg = "kernel_module must be true when given; leave it out to dump the processes of pid"
        raise AdhocParamError(_KERNEL_MODULE_FIELD, msg)


def _validate_printkey(tool: str, args: Mapping[str, Any]) -> None:
    """``key`` holds no line break, and a recursive walk starts from a key or a hive: all keys of all hives is not a result worth keeping."""
    key = args.get("key")
    if isinstance(key, str) and _NO_LINE_BREAK.search(key):
        msg = "key must not contain a line break"
        raise AdhocParamError(_KEY_FIELD, msg)
    # Volatility drops one trailing backslash before it splits the path, so that one is harmless; any other empty name is not.
    if isinstance(key, str) and "" in key.removesuffix("\\").split("\\"):
        msg = "key must be a path from the hive's root with single backslashes between names, none at the start, and no hive name (a leading or doubled backslash makes Volatility look for an empty name, which no hive has)"
        raise AdhocParamError(_KEY_FIELD, msg)
    if args.get("recurse") is True and "key" not in args and "offset" not in args:
        msg = f"{tool} needs a key or an offset to recurse from: a walk of every hive's every key is cut off by max_rows and not worth keeping; give offset alone to read one whole hive"
        raise AdhocParamError(_RECURSE_FIELD, msg)


def _validate_exactly_one(tool: str, args: dict[str, Any]) -> None:
    exactly_one = _EXACTLY_ONE.get(tool)
    if exactly_one is None:
        return
    given = {name for name in exactly_one if name in args}
    if len(given) != 1:
        msg = f"{tool} takes exactly one of {sorted(exactly_one)}"
        raise AdhocParamError(_SYMBOLS_FIELD, msg)


def _check_integer(name: str, spec: ArgSpec, value: object) -> None:
    if isinstance(value, list):
        # A caller that gives the array another tool takes (``pid`` of ``pe_headers.PEHeaders``) is told the shape this one needs.
        msg = f"{name} must be one integer, not an array (one request takes one value)"
        element = value[0] if len(value) == 1 else None
        if type(element) is int and (spec.minimum is None or element >= spec.minimum) and (spec.maximum is None or element <= spec.maximum):
            msg = f"{msg}: give {element}, not [{element}]"
        raise AdhocParamError(name, msg)
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"{name} must be an integer"
        raise AdhocParamError(name, msg)
    if spec.minimum is not None and value < spec.minimum:
        msg = f"{name} must be at least {spec.minimum}"
        raise AdhocParamError(name, msg)
    if spec.maximum is not None and value > spec.maximum:
        msg = f"{name} must be at most {spec.maximum}"
        raise AdhocParamError(name, msg)


def _check_string(name: str, spec: ArgSpec, value: object) -> None:
    if not isinstance(value, str):
        msg = f"{name} must be a string"
        raise AdhocParamError(name, msg)
    if not value:
        msg = f"{name} must not be empty"
        raise AdhocParamError(name, msg)
    if "\x00" in value:
        msg = f"{name} must not hold a NUL character"
        raise AdhocParamError(name, msg)
    if spec.max_bytes is not None and len(value.encode("utf-8")) > spec.max_bytes:
        msg = f"{name} must be at most {spec.max_bytes} bytes"
        raise AdhocParamError(name, msg)


def _check_boolean(name: str, spec: ArgSpec, value: object) -> None:  # noqa: ARG001 - every kind check takes the same arguments
    if not isinstance(value, bool):
        msg = f"{name} must be a boolean"
        raise AdhocParamError(name, msg)


def _check_enum(name: str, spec: ArgSpec, value: object) -> None:
    if value not in spec.choices:
        msg = f"{name} must be one of {', '.join(spec.choices)}"
        raise AdhocParamError(name, msg)


def _check_yara(name: str, spec: ArgSpec, value: object) -> None:
    """The format a YARA value must have, because Volatility embeds it in a rule and a ``}`` would leave it."""
    _check_string(name, spec, value)
    assert isinstance(value, str)  # noqa: S101 - _check_string refused anything else
    if _NO_LINE_BREAK.search(value):
        msg = f"{name} must not contain a line break"
        raise AdhocParamError(name, msg)
    if value.startswith("{"):
        if not value.endswith("}") or not _YARA_HEX_BODY.fullmatch(value[1:-1]):
            msg = f"{name} must be a hex string: '{{' and '}}' around hex digits, '?' and whitespace"
            raise AdhocParamError(name, msg)
    elif value.startswith("/"):
        match = _YARA_REGEX.fullmatch(value)
        if match is None or _YARA_UNESCAPED_SLASH.search(match.group(1)):
            msg = f"{name} must be a regex: '/' around a body with no unescaped '/', then 'i' or 's'"
            raise AdhocParamError(name, msg)
    elif '"' in value or "\\" in value:
        msg = f"{name} must not contain '\"' or '\\\\'; give such a value as a hex string"
        raise AdhocParamError(name, msg)


def _check_array(name: str, spec: ArgSpec, value: object) -> list[Any]:
    """The array a value must be: a list of 1 to ``spec.max_items`` entries."""
    limit = spec.max_items or MAX_STRINGS
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        msg = f"{name} must be an array of 1 to {limit} entries"
        raise AdhocParamError(name, msg)
    return value


def _check_integer_array(name: str, spec: ArgSpec, value: object) -> None:
    if isinstance(value, int) and not isinstance(value, bool):
        # A caller that gives the one value it means (a pid of ``windows.pedump.PEDump``) is told the shape it needs. Its own value is
        # shown only when the array would accept it: an example that fails the next check is no help.
        try:
            _check_integer(f"{name}[0]", spec, value)
        except AdhocParamError:
            msg = f"{name} must be an array of integers, even for one value, and each integer must be between {spec.minimum or 0} and {spec.maximum}"
        else:
            msg = f"{name} must be an array of integers, even for one value: give [{value}], not {value}"
        raise AdhocParamError(name, msg)
    for index, element in enumerate(_check_array(name, spec, value)):
        _check_integer(f"{name}[{index}]", spec, element)


def _check_string_array(name: str, spec: ArgSpec, value: object) -> None:
    for index, element in enumerate(_check_array(name, spec, value)):
        field = f"{name}[{index}]"
        if not isinstance(element, str) or not element or element.startswith("-") or "\x00" in element:
            msg = f"{field} must be a string that is not empty, does not start with '-', and holds no NUL character"
            raise AdhocParamError(field, msg)
        if spec.max_bytes is not None and len(element.encode("utf-8")) > spec.max_bytes:
            msg = f"{field} must be at most {spec.max_bytes} bytes"
            raise AdhocParamError(field, msg)


def _check_strings(name: str, spec: ArgSpec, value: object) -> None:
    """Each entry is a position, ``{file, file_offset}``, the pair ``search_strings`` returns; the string itself is not passed."""
    for index, entry in enumerate(_check_array(name, spec, value)):
        field = f"{name}[{index}]"
        if not isinstance(entry, dict) or set(entry) != {"file", "file_offset"}:
            msg = f"{field} must hold exactly 'file' and 'file_offset'"
            raise AdhocParamError(field, msg)
        file, offset = entry["file"], entry["file_offset"]
        if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= MAX_FILE_OFFSET:
            msg = f"{field} file_offset must be an integer from 0 to {MAX_FILE_OFFSET}"
            raise AdhocParamError(field, msg)
        if not isinstance(file, str) or not file or "\x00" in file or _NO_LINE_BREAK.search(file):
            msg = f"{field} file must be a non-empty path with no line break or NUL character"
            raise AdhocParamError(field, msg)
        if spec.max_bytes is not None and len(file.encode("utf-8")) > spec.max_bytes:
            msg = f"{field} file must be at most {spec.max_bytes} bytes"
            raise AdhocParamError(field, msg)
        parts = file.replace("\\", "/").split("/")
        if PurePosixPath(file).is_absolute() or PureWindowsPath(file).anchor or ".." in parts:
            msg = f"{field} file must be a relative path inside the memory_dir, without '..'"
            raise AdhocParamError(field, msg)


def validate_strings_files(args: Mapping[str, Any], scanned: Collection[str]) -> None:
    """Refuse a ``strings`` entry whose ``file`` is not one the extraction scanned (the main image or a page file).

    ``scanned`` are the relative paths of those files in the ``memory_dir``. A request that passes holds positions of
    files ``search_strings`` could have returned; a ``.vmsn`` or any other file of the directory is refused.
    """
    for index, entry in enumerate(args.get("strings", ())):
        if entry["file"] not in scanned:
            field = f"strings[{index}]"
            msg = f"{field} file {entry['file']!r} is not the main image, a page file or hiberfil.sys of this memory_dir; use a file of a search_strings result"
            raise AdhocParamError(field, msg)


#: The check each kind in the table gets, so :func:`validate_args` never grows a branch of its own.
_KIND_CHECKS: dict[str, Callable[[str, ArgSpec, object], None]] = {
    "integer": _check_integer,
    "string": _check_string,
    "yara": _check_yara,
    "boolean": _check_boolean,
    "enum": _check_enum,
    "integer_array": _check_integer_array,
    "string_array": _check_string_array,
    "strings": _check_strings,
}


def write_strings_file(strings: Sequence[Mapping[str, Any]], path: Path) -> Path:
    """Write ``strings`` as one JSON line ``{"file", "file_offset"}`` per entry, the file ``string_mappings`` reads as ``strings_file``."""
    lines = (json.dumps({"file": entry["file"], "file_offset": entry["file_offset"]}, ensure_ascii=False) for entry in strings)
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", newline="\n")
    return path


def command_line_units(command: Sequence[str]) -> int:
    """The length of ``command`` as Windows would write it, in the UTF-16 code units ``CreateProcessW`` counts.

    ``surrogatepass`` keeps a path that holds the lone surrogates Python reads undecodable bytes as from failing the count.
    """
    return len(subprocess.list2cmdline(command).encode("utf-16-le", errors="surrogatepass")) // 2


def build_adhoc_command(  # noqa: PLR0913 -- the run's inputs, the plugin, its arguments and the two files the worker names
    *,
    vol_path: Path,
    inputs: MemoryInputs,
    tool: str,
    args: Mapping[str, Any],
    strings_file: Path | None = None,
    coverage_file: Path | None = None,
) -> list[str]:
    """The argv of one ad-hoc run: the analysis startup shape plus the plugin's arguments (06章「引数の受け渡し」).

    ``args`` is checked here before any value reaches the argv, so an invalid request cannot build a command;
    ``string_mappings.StringMappings`` takes the path of the file ``write_strings_file`` wrote instead of its positions.
    A single value travels as one ``--<option>=<value>`` element, an array element by element, and a boolean as a
    flag only when true, so no value can be read back as an option. A command line over
    :data:`MAX_COMMAND_LINE_CHARS` is refused here too, so that a request the bounds let through cannot be accepted and
    then fail to start.
    """
    validate_args(tool, args)
    if strings_file is not None and "strings" not in PLUGINS[tool]:
        msg = f"{tool} takes no strings file"
        raise ValueError(msg)
    if coverage_file is not None and tool not in COVERAGE_FILE_PLUGINS:
        msg = f"{tool} writes no coverage file"
        raise ValueError(msg)
    command = build_volatility_command(vol_path=vol_path, inputs=inputs, plugin=tool)
    _append_arguments(command, PLUGINS[tool], args, strings_file=strings_file)
    if coverage_file is not None:
        command.append(f"--coverage-file={coverage_file}")
    _require_launchable(command, tool)
    return command


def read_coverage_file(plugin: str, path: Path, requested: Sequence[int]) -> dict[str, Any]:
    """The coverage a plugin wrote for a job that otherwise completed, checked against the shape 06章 documents and the pids the job asked for.

    A missing file, a file that is not JSON and a document of another shape are the documented schema mismatch: a result is never published with a
    coverage that cannot be what the plugin counted (ADR-0212).
    """
    try:
        coverage = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        msg = f"{E_SCHEMA_MISMATCH}: {plugin}: the coverage file is missing or is not JSON: {exc}"
        raise ValueError(msg) from exc
    if (problem := _coverage_problem(coverage, requested)) is not None:
        msg = f"{E_SCHEMA_MISMATCH}: {plugin}: the coverage file {problem}"
        raise ValueError(msg)
    return {"processes": coverage["processes"], "pids_not_found": coverage["pids_not_found"]}


def _coverage_problem(coverage: object, requested: Sequence[int]) -> str | None:
    """What is wrong with a ``pe_headers`` coverage document, or ``None`` when it has the documented shape and accounts for each requested pid once."""
    if not isinstance(coverage, dict) or set(coverage) != {"processes", "pids_not_found"}:
        return "does not have exactly processes and pids_not_found"
    processes, not_found = coverage["processes"], coverage["pids_not_found"]
    if not (isinstance(processes, list) and isinstance(not_found, list)):
        return "has processes or pids_not_found that is not a list"
    for entry in processes:
        if (problem := _process_entry_problem(entry)) is not None:
            return problem
    return _pid_accounting_problem([entry["pid"] for entry in processes], not_found, requested)


def _pid_accounting_problem(seen: list[int], not_found: list[Any], requested: Sequence[int]) -> str | None:
    """Whether the pids of the entries and of ``pids_not_found`` are each requested pid once, in the order they were first requested."""
    if not all(_is_count(pid) for pid in not_found):
        return "has a pid in pids_not_found that is not a non-negative integer"
    asked = list(dict.fromkeys(requested))
    if len({*seen, *not_found}) != len(seen) + len(not_found) or {*seen, *not_found} != set(asked):
        return "does not account for each requested pid exactly once"
    if seen != [pid for pid in asked if pid in set(seen)] or not_found != [pid for pid in asked if pid in set(not_found)]:
        return "does not keep the order the pids were first requested in"
    return None


def _is_count(value: object) -> bool:
    """A non-negative integer; a bool is not one."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _process_entry_problem(entry: object) -> str | None:
    """What is wrong with one ``processes[]`` entry: ``pid``, ``process_name`` and ``mapped``, and, when mapped, counts that agree with each other."""
    if not isinstance(entry, dict) or not isinstance(entry.get("process_name"), str) or not _is_count(entry.get("pid")):
        return "has a process entry without a pid and a process_name"
    if entry.get("mapped") is False:
        return None if set(entry) == {"pid", "process_name", "mapped"} else "has an unmapped process with counts"
    unbacked = entry.get("unbacked_executable")
    if entry.get("mapped") is not True or set(entry) != {
        "pid",
        "process_name",
        "mapped",
        "regions",
        "regions_absent",
        "pages_present",
        "unbacked_executable",
    }:
        return "has a mapped process without exactly its counts"
    if not isinstance(unbacked, dict) or set(unbacked) != {"regions", "first_page_absent", "absent"}:
        return "has a process whose unbacked_executable is not regions, first_page_absent and absent"
    if not all(_is_count(count) for count in [entry["regions"], entry["regions_absent"], entry["pages_present"], *unbacked.values()]):
        return "has a count that is not a non-negative integer"
    ordered = unbacked["absent"] <= unbacked["first_page_absent"] <= unbacked["regions"] <= entry["regions"]
    return None if ordered and entry["regions_absent"] <= entry["regions"] else "has counts that contradict each other"


#: What ``string_mappings.StringMappings`` declares and writes, for the positions it is not asked about: those of an expanded
#: file, which are physical addresses and would be taken for places in the file (docs/mcp/06「対象とするプラグインと引数」).
STRING_MAPPINGS_TOOL = "string_mappings.StringMappings"
_HEX_TYPE = "volatility3.framework.renderers.format_hints.Hex"
STRING_MAPPINGS_HEADER: dict[str, Any] = {
    "columns": [
        {"name": name, "type": kind}
        for name, kind in (
            ("file", "builtins.str"),
            ("file_offset", "builtins.int"),
            ("physical_address", _HEX_TYPE),
            ("owner", "builtins.str"),
            ("pid", "builtins.int"),
            ("process_name", "builtins.str"),
            ("virtual_address", _HEX_TYPE),
            ("page_size", "builtins.int"),
        )
    ]
}


def unowned_string_record(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The ``typedjsonl`` record of a position with no owner and no physical address."""
    unknown = [{"absent": "NotApplicableValue"}] * (len(STRING_MAPPINGS_HEADER["columns"]) - 2)
    return {"values": [entry["file"], entry["file_offset"], *unknown]}


def convert_adhoc_rows(
    plugin: str,
    lines: Iterable[dict[str, Any]],
    *,
    keep_file_output: bool = False,
) -> tuple[list[dict[str, str]], Iterator[dict[str, Any]]]:
    """The columns and the rows of one plugin's ``typedjsonl`` output, by 10.1's rules with no catalog entry.

    ``lines`` starts with the column declaration; the columns follow it and the rows follow that. A ``datetime``
    column also carries its ``_unix_ms`` twin, and the reason for every value the plugin did not give stays in
    ``details.absent``, as in :func:`~atoami.runners.memory.convert.convert_rows`.
    ``keep_file_output`` keeps the ``File output`` column as ``file_output``, for the rows of a dump job.
    """

    def mismatch(detail: str) -> ValueError:
        return ValueError(f"{E_SCHEMA_MISMATCH}: {plugin}: {detail}")

    iterator = iter(lines)
    header = next(iterator, None)
    if not isinstance(header, dict) or not isinstance(header.get("columns"), list):
        msg = "the output has no column declaration on its first line"
        raise mismatch(msg)
    try:
        declared = tuple(DeclaredColumn(name=column["name"], type=column["type"]) for column in header["columns"])
    except (KeyError, TypeError):
        msg = "the column declaration is malformed"
        raise mismatch(msg) from None

    columns = convert_columns(declared, keep_excluded=keep_file_output)

    # What the declared columns convert to; the declaration excludes columns the run does not carry.
    kept = [(index, column) for index, column in enumerate(declared) if keep_file_output or column.name != EXCLUDED_COLUMN]
    converted = dict(zip((index for index, _ in kept), columns, strict=True))

    def rows() -> Iterator[dict[str, Any]]:
        for row_index, line in enumerate(iterator):
            values = line.get("values")
            if not isinstance(values, list) or len(values) != len(declared):
                msg = f"row {row_index} does not hold {len(declared)} values"
                raise mismatch(msg)
            record: dict[str, Any] = {}
            absent, _ = _fill_columns(plugin, converted, values, record, multi_time=False)
            record["details"] = {"absent": absent} if absent else {}
            yield record

    column_types: list[dict[str, str]] = []
    for column in columns:
        column_types.append({"name": column.name, "type": column.kind})
        if column.unix_ms_name:
            column_types.append({"name": column.unix_ms_name, "type": "integer"})
    return column_types, rows()


def _append_arguments(command: list[str], specs: Mapping[str, ArgSpec], args: Mapping[str, Any], *, strings_file: Path | None = None) -> None:
    """Append the request's arguments to ``command`` as one option each (06章「引数の受け渡し」)."""
    for name, spec in specs.items():
        if name not in args:
            continue
        value = args[name]
        option = f"--{name.replace('_', '-')}"
        if spec.kind == "strings":
            if strings_file is None:
                msg = "write the strings argument with write_strings_file before building its command"
                raise ValueError(msg)
            # The file stands in for the URI argument, whose CLI name is ``--strings-file`` (06章「引数の受け渡し」).
            command.append(f"--strings-file={strings_file}")
        elif spec.kind == "boolean":
            if value:
                command.append(option)
        elif spec.kind in {"integer_array", "string_array"}:
            command.append(option)
            command.extend(str(element) for element in value)
        else:
            command.append(f"{option}={value}")


def _require_launchable(command: list[str], tool: str) -> None:
    length = command_line_units(command)
    if length > MAX_COMMAND_LINE_CHARS:
        msg = f"the command line of {tool} would be {length} UTF-16 code units, over the limit of {MAX_COMMAND_LINE_CHARS}; give fewer or shorter values"
        raise AdhocParamError(_ARGS_FIELD, msg)


def build_dump_command(*, vol_path: Path, inputs: MemoryInputs, tool: str, args: Mapping[str, Any], output_dir: Path) -> list[str]:
    """The argv of one dump run: the analysis startup shape, ``-o`` at ``output_dir``, then the plugin and its arguments.

    ``windows.memmap.Memmap`` also gets ``--dump``, which is the plugin's only way to write the memory out and is
    never the request's to give; ``windows.vadinfo.VadInfo`` gets ``--dump`` and ``--maxsize=0`` the same way. The command line is held to the same limit as an ad-hoc run's.
    """
    validate_dump_args(tool, args)
    # A request that names file objects by address is the one whose reason matters most and whose log is short: the plugin says why an
    # address could not be read only at its detail level. ``pid`` and ``filter`` walk every handle, and at that level every other file
    # object adds a line, which would push the reason out of the lines a result keeps.
    detailed = tool == DUMPFILES_PLUGIN and bool({"virtaddr", "physaddr"} & set(args))
    command = build_volatility_command(
        vol_path=vol_path, inputs=inputs, plugin=tool, output_dir=output_dir, verbosity=DUMPFILES_DETAIL_VERBOSITY if detailed else DEBUG_VERBOSITY
    )
    _append_arguments(command, DUMP_PLUGINS[tool], args)
    if tool == MEMMAP_PLUGIN:
        command.append("--dump")
    elif tool == VADINFO_PLUGIN:
        # ``--maxsize=0`` lifts Volatility's own 1 GiB limit, so that ``max_bytes`` is the only bound on a region (06章).
        command.extend(("--dump", "--maxsize=0"))
    _require_launchable(command, tool)
    return command


_E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"


class AdhocJobFailure(RuntimeError):  # noqa: N818 -- names the job's end state, not a generic *Error
    """A failure a job's worker names with its own error code, such as a cancel request before the tool started.

    ``details`` are the machine-readable facts the finish record keeps beside the code (an over-large dump's ``max_bytes``).
    """

    def __init__(self, error_code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{error_code}: {message}")
        self.error_code = error_code
        self.details = details or {}


@contextlib.contextmanager
def _reading_job_file(path: Path) -> Iterator[None]:
    try:
        yield
    except OSError:
        msg = (
            f"the file this job wrote ({path.name}) is missing or cannot be opened; antivirus software may have removed or "
            "blocked it (check its detection history)"
        )
        raise AdhocJobFailure(_E_TOOL_EXEC_FAILED, msg) from None


def require_job_file(path: Path) -> None:
    """Fail with ``E_TOOL_EXEC_FAILED`` when a file this job wrote for its tool cannot be read back (06章「規則のファイルが消えた・開けない」).

    The tool's own failure reads as broken rules, or as nothing an examiner can act on. The message names the file only.
    """
    with _reading_job_file(path), path.open("rb") as handle:
        handle.read(1)


def sha256_of_job_file(path: Path) -> str:
    """The sha256 of a file this job wrote for its tool; one that cannot be read fails as :func:`require_job_file` does."""
    with _reading_job_file(path):
        return sha256_of_file(path)


def typedjsonl_records(plugin: str, lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """The parsed ``typedjsonl`` records of the tool's stdout; a line that is not JSON is the documented schema mismatch."""
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError as exc:
            msg = f"{E_SCHEMA_MISMATCH}: {plugin}: stdout line is not JSON: {exc}"
            raise ValueError(msg) from exc
        if isinstance(record, dict):
            yield record
        else:
            msg = f"{E_SCHEMA_MISMATCH}: {plugin}: stdout line is not an object"
            raise TypeError(msg)
