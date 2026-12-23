# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``memprocfs.string_owner`` (docs/mcp/06-evidence-access.md「MemProcFSの文字列の持ち主」, ADR-0213).

The argument table, the driver's ``owner`` argv and the conversion of the rows the driver prints into the rows of the result. The layout of
the image file and the PFN database are the driver's business (:mod:`atoami.runners.memory.memprocfs_driver.driver`): nothing here opens a
case, a job or a process.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Final

from atoami.runners.memory.adhoc import PLUGINS, ArgSpec, validate_each_argument
from atoami.runners.memory.convert import E_SCHEMA_MISMATCH

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path

    from atoami.runners.memory.memprocfs import MemProcFSInputs

#: The catalog's name of the tool, the key ``tools.yaml`` and the access log know MemProcFS by, and what a result names it.
TOOL: Final = "memprocfs.string_owner"
TOOLS_KEY: Final = "memprocfs"
DISPLAY_NAME: Final = "MemProcFS"

#: The one argument: the same positions, under the same bounds and checks, as the Volatility plugin takes (``string_mappings.StringMappings``);
#: it takes no ``pid``, since the PFN database names the owner itself.
ARGS: dict[str, ArgSpec] = {"strings": PLUGINS["string_mappings.StringMappings"]["strings"]}

#: The columns of a row (06章): declared here because the driver prints rows of its own shape.
COLUMNS: tuple[tuple[str, str], ...] = (
    ("file", "text"),
    ("file_offset", "integer"),
    ("physical_address", "address"),
    ("owner", "text"),
    ("pid", "integer"),
    ("process_name", "text"),
    ("virtual_address", "address"),
    ("page_state", "text"),
    ("page_kind", "text"),
    ("verified", "boolean"),
)

#: The values of ``owner`` (06章).
OWNERS: Final = ("process", "kernel", "none", "pagefile", "unmapped")


def unasked_row(entry: Mapping[str, Any], *, in_expanded: bool, image: str) -> dict[str, Any]:
    """The row of a position the driver is not asked about (06章): ``unmapped`` in an expanded file, whose positions are physical addresses,
    and in an expanded main image; otherwise a page file's, which has no frame number."""
    owner = "unmapped" if in_expanded or entry["file"] == image else "pagefile"
    return {name: None for name, _kind in COLUMNS} | {"file": entry["file"], "file_offset": entry["file_offset"], "owner": owner}


def companion_file(image_path: Path) -> Path | None:
    """The VMware companion that decides the layout of a ``.vmem``: its ``.vmss``, else its ``.vmsn``; ``None`` when neither exists or the image is no ``.vmem``.

    The driver reads no companion of any other image (one beside it only makes it refuse the image as flat, by being there), so none is chosen or hashed for one.

    Chosen once, as Volatility chooses (the ``.vmss`` first): the worker verifies this file against the integrity table, and the driver is
    given the same path and reads nothing else, so the bytes that decide the layout are the verified ones (ADR-0213).
    """
    if image_path.suffix.lower() != ".vmem":
        return None
    return next((path for path in (image_path.with_suffix(".vmss"), image_path.with_suffix(".vmsn")) if path.is_file()), None)


def validate_args(tool: object, args: object) -> None:
    """Refuse a request the table cannot run, as :class:`AdhocParamError` naming the offending argument."""
    validate_each_argument({TOOL: ARGS}, tool, args)


def build_owner_command(  # noqa: PLR0913 -- the interpreter, the script, what MemProcFS reads, the positions, the image's name and its companion
    *, python_path: Path, driver_path: Path, inputs: MemProcFSInputs, strings_file: Path, image_name: str, companion: Path | None
) -> list[str]:
    """The argv of the driver's ``owner``, run with the venv's Python in isolated mode.

    MemProcFS gets ``-device``, the page files, ``-disable-python`` and ``-waitinitialize`` and nothing of forensic mode or the Elastic License;
    ``image_name`` is the main image as the request's ``file`` spells it (relative to the ``memory_dir``); ``companion`` is the verified VMware companion, if any.
    """
    return [
        str(python_path),
        "-I",
        str(driver_path),
        "owner",
        "--strings",
        str(strings_file),
        "--image",
        str(inputs.image_path),
        "--image-name",
        image_name,
        *([] if companion is None else ["--companion", str(companion)]),
        "--",
        *inputs.scan_arguments(),
    ]


def _mismatch(detail: str) -> ValueError:
    return ValueError(f"{E_SCHEMA_MISMATCH}: {TOOL}: {detail}")


def _address(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 64:
        msg = f"an address is not a 64-bit unsigned integer: {value!r}"
        raise _mismatch(msg)
    return f"0x{value:016x}"


def rows(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """The rows of the lines the driver printed: one JSON object per position, in the order the request gave them.

    The two addresses are ``0x`` and 16 lowercase hexadecimal digits (the virtual one includes the position inside the page); every other value is
    kept as the driver printed it, a missing one as ``None``.
    """
    names = [name for name, _kind in COLUMNS]
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            if record["owner"] not in OWNERS:
                msg = f"owner {record['owner']!r} is not one of {', '.join(OWNERS)}"
                raise _mismatch(msg)
            row = {name: record[name] for name in names}
            row["physical_address"] = _address(row["physical_address"])
            row["virtual_address"] = _address(row["virtual_address"])
        except (ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, ValueError) and str(exc).startswith(f"{E_SCHEMA_MISMATCH}: "):
                raise
            msg = f"a line is not an owner row: {exc}"
            raise _mismatch(msg) from None
        yield row
