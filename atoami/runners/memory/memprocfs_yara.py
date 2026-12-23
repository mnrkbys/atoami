# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``memprocfs.yara`` (docs/mcp/06-evidence-access.md「MemProcFSのYARA走査」, ADR-0208).

The argument table with the check every request passes, the rules file the worker writes into the job directory, the argv of the
driver's scan and the conversion of the matches the driver prints into rows. Nothing here opens a case, a job or a process:
acceptance, the worker and :mod:`atoami.runners.memory.memprocfs_driver.driver` build on these parts.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.memory.adhoc import MAX_INTEGER_VALUE, MAX_PID_VALUE, AdhocParamError, ArgSpec, validate_each_argument
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from pathlib import Path

    from atoami.runners.memory.memprocfs import MemProcFSInputs

#: The catalog's name of the tool, the key ``tools.yaml`` and the access log know MemProcFS by, and what a result names it.
TOOL: Final = "memprocfs.yara"
TOOLS_KEY: Final = "memprocfs"
DISPLAY_NAME: Final = "MemProcFS"

#: The most bytes of ``rules`` (06章「MemProcFSのYARA走査」), as for ``yara_x.scan``.
MAX_RULES_BYTES: Final = 262_144

#: The one file MemProcFS is given, in the job directory (09章「`adhoc/`」).
RULES_FILENAME: Final = "rules.yar"

#: MemProcFS stops a search after this many matches of rules whatever it is asked for (``VmmYara.max_results``).
MAX_RESULTS_LIMIT: Final = 0x10000

#: MemProcFS searches whole pages, and rounds both bounds it is given down to a page: the upper one is then exclusive, and a bound inside the first
#: page becomes 0, which it reads as "no bound" (5.19.4 and its binding).
PAGE_SHIFT: Final = 12
PAGE_MASK: Final = 0xFFFFFFFFFFFFF000
ADDRESS_LIMIT: Final = 1 << 64

#: The key of the second line of the driver's ``--version``, which says whether the YARA library is in the ``memprocfs`` package (ADR-0209).
YARA_LIBRARY_KEY: Final = "yara_library"


def parse_yara_library(version_output: str) -> bool | None:
    """Whether the driver's ``--version`` output says the YARA library is there; ``None`` when it does not say (the driver could not be asked)."""
    for line in version_output.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == YARA_LIBRARY_KEY and value.strip() in {"present", "absent"}:
            return value.strip() == "present"
    return None


def _venv_package_dirs(python_path: Path) -> list[Path]:
    venv = python_path.parent.parent
    return [
        path for pattern in ("lib/python*/site-packages/memprocfs", "Lib/site-packages/memprocfs") for path in venv.glob(pattern) if path.is_dir()
    ]


#: The names MemProcFS tries for its YARA library, in order: on Linux it loads ``vmmyara2.so`` when ``vmmyara.so`` cannot be loaded
#: (``vmm/vmmyarawrap.c``; the two depend on different OpenSSL versions). Kept in step with the driver's by a test.
LINUX_YARA_LIBRARIES: Final = ("vmmyara.so", "vmmyara2.so")
WINDOWS_YARA_LIBRARIES: Final = ("vmmyara.dll",)


def yara_library_paths(python_path: Path) -> list[Path]:
    """The YARA libraries MemProcFS may load that the venv whose Python is ``python_path`` has next to ``vmm.so``; empty when it has none."""
    names = WINDOWS_YARA_LIBRARIES if python_path.suffix == ".exe" else LINUX_YARA_LIBRARIES
    return [package / name for package in _venv_package_dirs(python_path) for name in names if (package / name).is_file()]


#: What else MemProcFS loads from its own directory on Linux and decides what it can read: compressed memory and PDB symbols
#: (docs/design/08「起動」, ADR-0230). Windows' counterparts come with the version, which the identity records.
LINUX_READER_LIBRARIES: Final = ("libMSCompression.so", "libpdbcrust.so", "libpdbcrust2.so")


def reader_library_paths(python_path: Path) -> list[Path]:
    """Those libraries as the venv whose Python is ``python_path`` has them next to ``vmm.so``; empty on Windows."""
    names = () if python_path.suffix == ".exe" else LINUX_READER_LIBRARIES
    return [package / name for package in _venv_package_dirs(python_path) for name in names if (package / name).is_file()]


def yara_library_in_venv(python_path: Path) -> bool | None:
    """Whether the venv whose Python is ``python_path`` has the YARA library next to ``vmm.so``, read from the files; no program is started.

    ``None`` when the venv has no ``memprocfs`` package to look in (a stand-in, or a venv not yet synced): only the worker finds out whether it can run.
    """
    return None if not _venv_package_dirs(python_path) else bool(yara_library_paths(python_path))


RULES_FIELD: Final = "rules"
RULE_SET_FIELD: Final = "rule_set"
PID_FIELD: Final = "pid"
ADDRESS_MIN_FIELD: Final = "address_min"
ADDRESS_MAX_FIELD: Final = "address_max"

#: The arguments, as the table of 06章 lists them. ``rules`` is the source and ``rule_set`` a name the server resolves
#: (:mod:`atoami.runners.files.yara_rule_sets`); exactly one of the two is given.
ARGS: dict[str, ArgSpec] = {
    RULES_FIELD: ArgSpec("string", max_bytes=MAX_RULES_BYTES),
    RULE_SET_FIELD: ArgSpec("string"),
    PID_FIELD: ArgSpec("integer", maximum=MAX_PID_VALUE),
    ADDRESS_MIN_FIELD: ArgSpec("integer", maximum=MAX_INTEGER_VALUE),
    ADDRESS_MAX_FIELD: ArgSpec("integer", maximum=MAX_INTEGER_VALUE),
}

#: The columns of a row (06章): declared here because the driver prints the matches of a rule, not rows.
COLUMNS: tuple[tuple[str, str], ...] = (
    ("pid", "integer"),
    ("rule", "text"),
    ("tags", "text"),
    ("meta", "text"),
    ("pattern", "text"),
    ("address", "address"),
)

#: The text MemProcFS's YARA reads any file for (``include``). Refused wherever it stands, in the request's rules and in the files of a rule
#: set, as for ``yara_x.scan``: telling the statement from a comment or a string means parsing YARA, and the file handed over must be
#: exactly what the recorded SHA-256 describes.
REFUSED_TEXT: Final = "include"

#: What the driver says on its standard error when MemProcFS could not load the rules; the worker turns it into ``E_ADHOC_RULES_INVALID``.
RULES_NOT_LOADED_MARK: Final = "memprocfs-driver: the rules were not loaded"

#: The exit code of the driver for that.
RULES_NOT_LOADED_EXIT: Final = 3


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run, as :class:`AdhocParamError` naming the offending argument."""
    _, arguments = validate_each_argument({TOOL: ARGS}, tool, args)
    if (RULES_FIELD in arguments) == (RULE_SET_FIELD in arguments):
        msg = f"give exactly one of {RULES_FIELD} (the rules' source) and {RULE_SET_FIELD} (the name of a rule set of the server)"
        raise AdhocParamError(RULES_FIELD, msg)
    if REFUSED_TEXT in arguments.get(RULES_FIELD, ""):
        msg = (
            f"rules must not contain the text {REFUSED_TEXT!r}, wherever it stands (a comment and a string included): "
            "include reads files of this machine; write a string you look for as a hex string"
        )
        raise AdhocParamError(RULES_FIELD, msg)
    low, high = arguments.get(ADDRESS_MIN_FIELD), arguments.get(ADDRESS_MAX_FIELD)
    if low is not None and high is not None and low > high:
        msg = f"{ADDRESS_MIN_FIELD} must be at most {ADDRESS_MAX_FIELD}"
        raise AdhocParamError(ADDRESS_MIN_FIELD, msg)


def rules_text(args: dict[str, Any], rule_files: Sequence[Path]) -> str:
    """The text of ``rules.yar``: the request's ``rules``, or the rule set's files read once, one line feed between them.

    The line feed keeps the last line comment of a file that does not end in one from taking in the first line of the next. The caller refuses
    the text that holds :func:`contains_include`: its ``include`` would read what the concatenation cannot show.
    """
    if RULES_FIELD in args:
        return str(args[RULES_FIELD])
    texts = [file.read_text(encoding="utf-8", errors="replace") for file in rule_files]
    return "\n".join(texts)


def contains_include(text: str) -> bool:
    """Whether ``text`` holds the refused :data:`REFUSED_TEXT`, wherever it stands."""
    return REFUSED_TEXT in text


def sha256_of(text: str) -> str:
    """The SHA-256 of ``rules.yar`` as MemProcFS is given it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def library_range(args: dict[str, Any]) -> tuple[int | None, int | None]:
    """The bounds to give MemProcFS for ``address_min`` and ``address_max``, which are inclusive: the pages that hold them are searched whole.

    The lower bound is rounded down to its page. The upper one is MemProcFS's exclusive page-aligned bound, the page after the one that holds
    ``address_max``, so that a value in the first page is not rounded down to 0 (which MemProcFS reads as no bound at all) and the search is never
    wider than the pages that hold the range. A bound that is not given, or that reaches the end of the address space, is ``None``: none is passed.
    """
    low, high = args.get(ADDRESS_MIN_FIELD), args.get(ADDRESS_MAX_FIELD)
    lower = None if low is None else low & PAGE_MASK
    upper = None if high is None else ((high >> PAGE_SHIFT) + 1) << PAGE_SHIFT
    return lower, None if upper is None or upper >= ADDRESS_LIMIT else upper


def build_scan_command(  # noqa: PLR0913 -- the interpreter, the script, what MemProcFS reads, the rules file, the request and the bound
    *, python_path: Path, driver_path: Path, inputs: MemProcFSInputs, rules_path: Path, args: dict[str, Any], max_results: int
) -> list[str]:
    """The argv of the driver's scan, run with the venv's Python in isolated mode.

    MemProcFS gets ``-device``, the page files, ``-disable-python`` and ``-waitinitialize`` and nothing of forensic mode or the Elastic
    License; ``max_results`` is the most matches of rules the driver asks it for, never more than MemProcFS accepts.
    """
    command = [
        str(python_path),
        "-I",
        str(driver_path),
        "scan",
        "--rules",
        str(rules_path),
        "--max-results",
        str(min(max_results, MAX_RESULTS_LIMIT)),
    ]
    if PID_FIELD in args:
        command += ["--pid", str(args[PID_FIELD])]
    lower, upper = library_range(args)
    for option, value in (("--address-min", lower), ("--address-max", upper)):
        if value is not None:
            command += [option, str(value)]
    return [*command, "--", *inputs.scan_arguments()]


def _mismatch(detail: str) -> ValueError:
    return ValueError(f"{E_SCHEMA_MISMATCH}: {TOOL}: {detail}")


def _address(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 64:
        msg = f"an address is not a 64-bit unsigned integer: {value!r}"
        raise _mismatch(msg)
    return f"0x{value:016x}"


def rows(lines: Iterable[str], *, pid: int | None) -> Iterator[dict[str, Any]]:
    """The rows of the matches the driver printed, one JSON object per match of a rule, in the order MemProcFS returned them.

    A match is ``{"id", "tags", "meta", "matches"}`` as MemProcFS gives it: ``matches`` maps each string's identifier to the addresses it
    matched at. One row is one rule, string and address; a rule with no string to name (it matched on its condition alone) is one row without
    ``pattern`` and ``address``. ``tags`` and ``meta`` are JSON text; ``address`` is ``0x`` and 16 lowercase hexadecimal digits, virtual
    with a ``pid`` and physical without.
    """
    for line in lines:
        if not line.strip():
            continue
        try:
            match = json.loads(line)
            common = {
                "pid": pid,
                "rule": match["id"],
                "tags": json.dumps(match["tags"], ensure_ascii=False),
                "meta": json.dumps(match["meta"], ensure_ascii=False),
            }
            strings = match["matches"]
            if not strings:
                yield {**common, "pattern": None, "address": None}
            for pattern, addresses in strings.items():
                for address in addresses:
                    yield {**common, "pattern": pattern, "address": _address(address)}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            if isinstance(exc, ValueError) and str(exc).startswith(f"{E_SCHEMA_MISMATCH}: "):
                raise
            msg = f"a line is not a match of a rule: {exc}"
            raise _mismatch(msg) from None
