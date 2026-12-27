# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Runs MemProcFS's forensic mode and copies its CSVs out (docs/design/08-runner-contract.md「起動」, ADR-0208).

This script is started by the Python of the ``memprocfs`` venv, as ``python -I driver.py ...``, and imports nothing of this package: MemProcFS
(AGPL-3.0, native code) never runs inside the worker or the server, so that a crash or a hang in it ends one child process, which the worker can
time out or cancel (ADR-0081). ``-I`` is required: it keeps the environment's settings and this script's directory out of ``sys.path``.

    python -I driver.py --version     # the version, then ``yara_library: present`` or ``absent``
    python -I driver.py --output-dir DIR [--required NAME.csv ...] -- <arguments for memprocfs.Vmm>
    python -I driver.py scan --rules FILE --max-results N [--pid P] [--address-min A] [--address-max B] -- <arguments for memprocfs.Vmm>
    python -I driver.py owner --strings FILE --image PATH --image-name NAME [--companion PATH] -- <arguments for memprocfs.Vmm>
    python -I driver.py vad-dump --pid P --address A --output-dir DIR --max-bytes N -- <arguments for memprocfs.Vmm>
    python -I driver.py pe-headers --pid P [--pid P ...] --coverage-file FILE -- <arguments for memprocfs.Vmm>
    python -I driver.py hibernation --file PATH [--read]

It opens the image without mounting it, waits until forensic mode has finished, copies every file of ``/forensic/csv/`` into ``DIR`` and prints
one JSON object on standard output: the ``memprocfs`` version and the name and size of each copied file. It fails (non-zero exit, the reason on
standard error) when a ``--required`` CSV is missing or a copy is short.

``scan`` searches memory for the rules of ``FILE`` instead (``memprocfs.yara``, docs/mcp/06-evidence-access.md): the memory of process ``P``
(``Process.search_yara``), or physical memory without ``--pid`` (``Vmm.search_yara``). It prints one JSON object per match of a rule, as MemProcFS
returns them (``id``, ``tags``, ``meta`` and ``matches``, a string identifier to the addresses it matched at), and exits 3 with
``RULES_NOT_LOADED`` on standard error when the search ended without success having read nothing: MemProcFS gives no other sign that the rules
could not be loaded, and a rule that does not compile is the usual cause.

``owner`` turns the positions of strings in the image file into the owner the PFN database names for their physical page
(``memprocfs.string_owner``, ADR-0213): one JSON object per position of ``FILE`` (JSON Lines of ``{"file", "file_offset"}``). A position in the main
image (``--image-name`` is its name as ``file`` spells it, ``--image`` its path) is converted to a physical address only through a layout the
image itself confirms (:func:`image_layout`), and only when the page at that address, read through MemProcFS, equals the page of the file; any other
file is a page file, which has no frame number.

``vad-dump`` writes the region (VAD) of process ``P`` that contains ``A`` into ``DIR`` as ``pid.<P>.vad.0x<start>-0x<end>.dmp`` (the name
``windows.vadinfo.VadInfo`` gives, so the dump tooling treats both alike) and prints one JSON object: ``{"row": ..., "coverage": ...}``, the row of the
result and the page-by-page record ADR-0217 defines (``coverage`` has the shape of one entry of the Volatility sidecar). The pages are read with
``Process.memory.read_scatter``: its per-page flag ``f`` says whether MemProcFS could read the page (it fills the data with zeros when it could not), so the
absent pages are known at the time they are read (ADR-0218). It prints ``{"too_large": <bytes>}`` and writes nothing when the region is over ``--max-bytes``,
and nothing at all when the process or the region is not found.

``pe-headers`` finds the PE headers in the regions of the given processes with the decisions of ``tool_shared/pe_parse.py`` (the file the Volatility
plugin loads too), over the pages ``read_scatter`` could read. It writes the coverage counts to ``--coverage-file`` before the first row, in the shape the
Volatility plugin writes them, and prints one JSON object ``{"row": ...}`` per header.

``hibernation`` opens a Windows hibernation file with the LeechCore library of the ``memprocfs`` package, through its C interface (``leechcore.h``;
``hibr://file=PATH``, as a plain path it did not recognize would be a raw dump), for the strings extraction
(docs/design/08-runner-contract.md「圧縮されたメモリイメージの展開」, ADR-0227, ADR-0231). Nothing of the operating system in it is analyzed. It prints the
size of the physical address space, or with ``--read`` writes that many bytes of memory to standard output. A page the file has no data for is zeros,
as LeechCore returns it; a page it cannot read fails the run. LeechCore's own messages go to standard error.

``store-pages`` writes each distinct page of the Windows compression store that the processes' page tables lead to, and a table of who holds it,
for the strings extraction (docs/design/08-runner-contract.md「圧縮メモリのストア」, ADR-0232). It prints one JSON object of the counts.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import struct
import sys
import time
import unicodedata
from importlib.metadata import distribution, version
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

#: The first release whose builds for other than Windows convert times as UTC (ADR-0283).
POSIX_MINIMUM_VERSION = (5, 19, 8)
#: A whole version as PEP 440 writes it (the venv has no ``packaging``); a string that is not one says nothing about the release.
VERSION_PATTERN = re.compile(
    r"v?(?P<release>\d+(?:\.\d+)*)"
    r"(?P<pre>[._-]?(?:alpha|beta|preview|pre|rc|a|b|c)[._-]?\d*)?"
    r"(?P<post>-\d+|[._-]?(?:post|rev|r)[._-]?\d*)?"
    r"(?P<dev>[._-]?dev[._-]?\d*)?"
    r"(?:\+[a-z0-9]+(?:[._-][a-z0-9]+)*)?",
    re.IGNORECASE,
)

#: How much of a CSV one ``vfs.read`` asks for. MemProcFS 5.19.4 failed with 16 MiB reads of a 20 MB file (``Vfs.read(): Failed.``).
CHUNK_BYTES = 1 << 20
POLL_SECONDS = 1.0
CSV_DIRECTORY = "/forensic/csv/"
#: Kept in step with ``memprocfs_yara.RULES_NOT_LOADED_MARK`` and ``RULES_NOT_LOADED_EXIT`` by a test: this script imports nothing of the package.
RULES_NOT_LOADED = "memprocfs-driver: the rules were not loaded"
RULES_NOT_LOADED_EXIT = 3
PROGRESS_FILE = "/forensic/progress_percent.txt"
#: Kept in step with ``memprocfs_yara.YARA_LIBRARY_KEY`` by the same test: the key of the second line of ``--version``.
YARA_LIBRARY_KEY = "yara_library"


def load_leechcore() -> Any:  # noqa: ANN401 -- ctypes.CDLL
    """The LeechCore library that is part of the ``memprocfs`` package."""
    name = "leechcore.dll" if sys.platform == "win32" else "leechcore.so"
    return ctypes.CDLL(str(Path(str(distribution("memprocfs").locate_file("memprocfs"))) / name))


def open_vmm(arguments: list[str]) -> Any:  # noqa: ANN401 -- memprocfs.Vmm
    """Open the image without mounting it; the only place this module imports ``memprocfs``, which only the venv of that name has."""
    # ``memprocfs`` swallows a failure to load its libraries and then reports only that ``vmmpyc`` is missing; loading LeechCore first names the
    # real cause (on Linux, an OS library such as libusb-1.0.so.0, ADR-0210).
    load_leechcore()
    import memprocfs  # type: ignore[import-not-found]  # noqa: PLC0415 -- only this child process loads it

    return memprocfs.Vmm(arguments)


def wait_for_forensic_mode(vmm: Any) -> None:  # noqa: ANN401 -- memprocfs.Vmm, which this module does not import at module level
    """Block until ``/forensic/progress_percent.txt`` reads 100. The caller's timeout is what ends a forensic mode that never finishes."""
    while True:
        try:
            if vmm.vfs.read(PROGRESS_FILE).decode("ascii", errors="replace").strip() == "100":
                return
        except Exception:  # noqa: BLE001, S110 -- the file does not exist until forensic mode has started
            pass
        time.sleep(POLL_SECONDS)


def copy_csvs(vmm: Any, output_dir: Path) -> dict[str, int]:  # noqa: ANN401
    """Copy every file of the CSV directory into ``output_dir``, a chunk at a time; the names and sizes copied."""
    output_dir.mkdir(parents=True, exist_ok=True)
    copied: dict[str, int] = {}
    for name, info in sorted(vmm.vfs.list(CSV_DIRECTORY).items()):
        if info["f_isdir"]:
            continue
        size = int(info["size"])
        written = 0
        with (output_dir / name).open("wb") as target:
            while written < size:
                chunk = vmm.vfs.read(CSV_DIRECTORY + name, min(CHUNK_BYTES, size - written), written)
                if not chunk:
                    break
                target.write(chunk)
                written += len(chunk)
        if written != size:
            msg = f"{name}: copied {written} of {size} bytes"
            raise RuntimeError(msg)
        copied[name] = size
    return copied


#: A segment of an image file: ``(file_offset, length, physical_address)``.
Segment = tuple[int, int, int]

PAGE_SIZE = 4096
#: The signature a 64-bit crash dump starts with, where its ``DumpType`` (``1``: a full dump, whose data follow the header run by run; ``5``: a bitmap
#: dump, which they do not) and its physical memory runs (``NumberOfRuns``, then ``BasePage`` and ``PageCount`` of each) are, and its header's size.
CRASH_DUMP_SIGNATURE = b"PAGEDU64"
CRASH_DUMP_TYPE_OFFSET = 0xF98
CRASH_DUMP_RUNS_COUNT_OFFSET = 0x88
CRASH_DUMP_RUNS_OFFSET = 0x98
CRASH_DUMP_HEADER_SIZE = 0x2000
CRASH_DUMP_FULL = 1
CRASH_DUMP_MAX_RUNS = 42  # the 704 bytes of the header's run table (16 bytes a run, after its 16-byte start)
#: What a file that is none of the layouts below may start with: a container this driver has no rule for, which is never taken as a flat image.
KNOWN_CONTAINER_SIGNATURES = (b"PAGEDUMP", b"PAGEDU64", b"EMiL", b"\x7fELF", b"hibr", b"HIBR", b"RSTR", b"WAKE")
#: The memory group of a VMware ``.vmss`` or ``.vmsn``: its header, group and tag layouts, and the magic values of its four versions.
VMWARE_MAGICS = (b"\xd0\xbe\xd2\xbe", b"\xd1\xba\xd1\xba", b"\xd2\xbe\xd2\xbe", b"\xd3\xbe\xd3\xbe")
VMWARE_HEADER = struct.Struct("<4sII")
VMWARE_GROUP = struct.Struct("<64sQQ")
#: The pages of the start and of the end of each physical range the flat-image check compares.
FLAT_CHECK_PAGES = 256


def _read_exactly(handle: Any, offset: int, length: int) -> bytes:  # noqa: ANN401 -- a binary file
    handle.seek(offset)
    return handle.read(length)


def crash_dump_segments(path: Path) -> list[Segment] | None:
    """The segments of a 64-bit full crash dump, from the runs of its own header; ``None`` for any other signature, ``DumpType`` or run total."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        header = _read_exactly(handle, 0, CRASH_DUMP_HEADER_SIZE)
    if len(header) < CRASH_DUMP_HEADER_SIZE or header[:8] != CRASH_DUMP_SIGNATURE:
        return None
    if struct.unpack_from("<I", header, CRASH_DUMP_TYPE_OFFSET)[0] != CRASH_DUMP_FULL:
        return None
    count = struct.unpack_from("<I", header, CRASH_DUMP_RUNS_COUNT_OFFSET)[0]
    if not 0 < count <= CRASH_DUMP_MAX_RUNS:
        return None
    segments: list[Segment] = []
    position = CRASH_DUMP_HEADER_SIZE
    for index in range(count):
        base_page, page_count = struct.unpack_from("<QQ", header, CRASH_DUMP_RUNS_OFFSET + 16 * index)
        length = page_count * PAGE_SIZE
        segments.append((position, length, base_page * PAGE_SIZE))
        position += length
    return segments if position == size and _unambiguous(segments, size) else None


VMWARE_MAX_GROUPS = 4096
VMWARE_LONG_DATA = (62, 63)  # a data length that says a size and the data follow
VMWARE_WIDTHS = (4, 8)
INDEX_WIDTH = 4


def _vmware_memory_group(meta: bytes) -> int | None:
    """Where the tags of the ``memory`` group start in a ``.vmss``/``.vmsn``; ``None`` when the file is not one this reads."""
    if len(meta) < VMWARE_HEADER.size:
        return None
    magic, _unknown, group_count = VMWARE_HEADER.unpack_from(meta, 0)
    if magic not in VMWARE_MAGICS or group_count > VMWARE_MAX_GROUPS:
        return None
    for group in range(group_count):
        position = VMWARE_HEADER.size + group * VMWARE_GROUP.size
        if position + VMWARE_GROUP.size > len(meta):
            return None
        name, tag_location, _ = VMWARE_GROUP.unpack_from(meta, position)
        if name.rstrip(b"\x00") == b"memory":
            return int(tag_location)
    return None


def _vmware_tags(meta: bytes) -> dict[tuple[str, tuple[int, ...]], int] | None:
    """The numeric tags of the ``memory`` group of a ``.vmss``/``.vmsn``; ``None`` when it is not a layout this reads."""
    offset = _vmware_memory_group(meta)
    if offset is None:
        return None
    version = meta[0] & 0xF
    tags: dict[tuple[str, tuple[int, ...]], int] = {}
    while offset + 2 <= len(meta):
        flags, name_len = meta[offset], meta[offset + 1]
        if flags == 0 and name_len == 0:
            return tags
        name = meta[offset + 2 : offset + 2 + name_len].decode("latin-1")
        indices_len = (flags >> 6) & 3
        index_at = offset + 2 + name_len
        indices = tuple(struct.unpack_from("<I", meta, index_at + INDEX_WIDTH * i)[0] for i in range(indices_len))
        data_at = index_at + INDEX_WIDTH * indices_len
        data_len = flags & 0x3F
        if data_len in VMWARE_LONG_DATA:
            width = VMWARE_WIDTHS[0] if version == 0 else VMWARE_WIDTHS[1]
            data_size = struct.unpack_from("<I" if width == VMWARE_WIDTHS[0] else "<Q", meta, data_at)[0]
            offset = data_at + 2 * width + 2 + data_size
        elif data_len in VMWARE_WIDTHS:
            tags[(name, indices)] = struct.unpack_from("<I" if data_len == VMWARE_WIDTHS[0] else "<Q", meta, data_at)[0]
            offset = data_at + data_len
        else:
            return None  # a width this does not read, so the tags after it cannot be placed
    return None


def _vmware_regions(tags: dict[tuple[str, tuple[int, ...]], int]) -> list[Segment] | None:
    count = tags.get(("regionsCount", ()))
    if not count:
        return None
    try:
        return sorted(
            (tags[("regionPageNum", (index,))] * PAGE_SIZE, tags[("regionSize", (index,))] * PAGE_SIZE, tags[("regionPPN", (index,))] * PAGE_SIZE)
            for index in range(count)
        )
    except KeyError:
        return None


def _unambiguous(segments: list[Segment], file_size: int) -> bool:
    """Whether the regions give one file-to-physical map: each is non-empty and inside the file, and no two overlap in the file or in physical memory."""
    if not segments or any(length <= 0 or start + length > file_size for start, length, _physical in segments):
        return False
    for key in (lambda segment: segment[0], lambda segment: segment[2]):
        ordered = sorted(segments, key=key)
        if any(key(after) < key(before) + before[1] for before, after in pairwise(ordered)):
            return False
    return True


def vmware_segments(path: Path, companion: Path | None) -> list[Segment] | None:
    """The segments of a ``.vmem`` from the regions of the companion the worker chose and verified; ``None`` without usable regions.

    The driver does not look for a companion itself: it reads the one it is given, so that the file whose bytes decide the layout is the file that was
    verified (ADR-0213).
    """
    if path.suffix.lower() != ".vmem" or companion is None:
        return None
    try:
        tags = _vmware_tags(companion.read_bytes())
    except (struct.error, OSError, UnicodeDecodeError):
        return None
    segments = None if tags is None else _vmware_regions(tags)
    # Regions that overlap, run past the file or are empty are not usable metadata: which of two physical ranges a file page belongs to is then undecided.
    return segments if segments is not None and _unambiguous(segments, path.stat().st_size) else None


def flat_image_confirmed(path: Path, vmm: Any, companion: Path | None) -> bool:  # noqa: ANN401 -- memprocfs.Vmm
    """Whether the file is a flat image: its offsets are its physical addresses (ADR-0213, decided by the user).

    A raw dump has no layout metadata, so the checks are these, all of them: not a ``.vmem`` and no ``.vmss``/``.vmsn`` beside it, no signature of a
    container, a size equal to the end of the last range of MemProcFS's physical memory map, and, in every range, the first non-zero page among its
    first :data:`FLAT_CHECK_PAGES` pages and the last non-zero page among its last ones equal to what MemProcFS reads at the same physical address.
    """
    if path.suffix.lower() == ".vmem" or companion is not None or path.with_suffix(".vmss").exists() or path.with_suffix(".vmsn").exists():
        return False
    ranges = [(int(base), int(length)) for base, length in vmm.maps.memmap()]
    if not ranges or path.stat().st_size != max(base + length for base, length in ranges):
        return False
    with path.open("rb") as handle:
        if _read_exactly(handle, 0, 8).startswith(KNOWN_CONTAINER_SIGNATURES):
            return False
        results = [_range_matches(handle, vmm, base, length) for base, length in ranges]
    # A range that is entirely zero is the one exception; any other range has to have been compared, and at least one has to have been.
    return all(result is not False for result in results) and any(result is True for result in results)


def _first_nonzero(handle: Any, pages: Iterable[int], base: int) -> int | None:  # noqa: ANN401 -- a binary file
    for page in pages:
        address = base + page * PAGE_SIZE
        data = _read_exactly(handle, address, PAGE_SIZE)
        if len(data) == PAGE_SIZE and data.count(0) != PAGE_SIZE:
            return address
    return None


def _range_matches(handle: Any, vmm: Any, base: int, length: int) -> bool | None:  # noqa: ANN401 -- a binary file and memprocfs.Vmm
    """``True`` when the range is compared at both ends and equal, ``False`` when a page differs or the range is not shown to be zero, ``None`` when it is entirely zero.

    The first non-zero page of the first :data:`FLAT_CHECK_PAGES` pages and the last non-zero page of the last ones are compared. When neither end
    window holds a non-zero page the whole range is read: a non-zero page anywhere in it is compared too, so a range is skipped only if it is zero.
    """
    pages = length // PAGE_SIZE
    window = min(pages, FLAT_CHECK_PAGES)
    first = _first_nonzero(handle, range(window), base)
    last = _first_nonzero(handle, reversed(range(max(0, pages - FLAT_CHECK_PAGES), pages)), base)
    if first is None and last is None:
        first = _first_nonzero(handle, range(pages), base)
        if first is None:
            return None
    return all(address is None or _read_exactly(handle, address, PAGE_SIZE) == _physical_page(vmm, address) for address in (first, last))


def image_layout(path: Path, vmm: Any, companion: Path | None = None) -> tuple[str, list[Segment] | None]:  # noqa: ANN401 -- memprocfs.Vmm
    """``(kind, segments)``: ``("crash_dump" | "vmware", segments)``, ``("flat", None)`` for a confirmed flat image, ``("unmapped", None)`` for the rest."""
    segments = crash_dump_segments(path)
    if segments is not None:
        return "crash_dump", segments
    segments = vmware_segments(path, companion)
    if segments is not None:
        return "vmware", segments
    return ("flat", None) if flat_image_confirmed(path, vmm, companion) else ("unmapped", None)


def _physical_page(vmm: Any, address: int) -> bytes | None:  # noqa: ANN401 -- memprocfs.Vmm
    try:
        return bytes(vmm.memory.read(address, PAGE_SIZE))
    except Exception:  # noqa: BLE001 -- MemProcFS raises a RuntimeError for a page it cannot read
        return None


def physical_address(kind: str, segments: list[Segment] | None, file_offset: int) -> int | None:
    """The physical address a layout gives ``file_offset``; ``None`` where the layout holds nothing."""
    if kind == "flat":
        return file_offset
    for start, length, physical in segments or []:
        if start <= file_offset < start + length:
            return physical + (file_offset - start)
    return None


KERNEL_ADDRESS_BOUND = 1 << 63
KERNEL_PID = 4


def _owner_row(pfn: int, record: dict[str, Any] | None, vmm: Any) -> dict[str, Any]:  # noqa: ANN401 -- memprocfs.Vmm
    """The owner columns of one frame: what its PFN record says, and whether the claimed ``(pid, va)`` translates back to the frame."""
    if record is None:
        return {"owner": "none", "pid": None, "process_name": None, "virtual_address": None, "page_state": None, "page_kind": None, "verified": None}
    pid, address = int(record["pid"]), int(record["va"])
    state, kind = record.get("tp"), record.get("tpex")
    if pid == 0:
        return {"owner": "none", "pid": None, "process_name": None, "virtual_address": None, "page_state": state, "page_kind": kind, "verified": None}
    owner = "kernel" if pid == KERNEL_PID or address >= KERNEL_ADDRESS_BOUND else "process"
    name = None
    try:
        process = vmm.process(pid)
        name = process.fullname or process.name
        translated = process.memory.virt2phys(address) >> 12
    except Exception:  # noqa: BLE001 -- a process that is gone, or an address that does not translate, cannot be checked: the verdict is missing, not false
        return {
            "owner": owner,
            "pid": pid,
            "process_name": name,
            "virtual_address": address,
            "page_state": state,
            "page_kind": kind,
            "verified": None,
        }
    verified = translated == pfn
    return {
        "owner": owner,
        "pid": pid,
        "process_name": name,
        "virtual_address": address,
        "page_state": state,
        "page_kind": kind,
        "verified": verified,
    }


_NO_OWNER = {"owner": None, "pid": None, "process_name": None, "virtual_address": None, "page_state": None, "page_kind": None, "verified": None}


def _physical_addresses(vmm: Any, options: argparse.Namespace, positions: list[dict[str, Any]]) -> list[int | None]:  # noqa: ANN401 -- memprocfs.Vmm
    """The physical address of each position of the main image that its layout gives and whose page equals the page of the file; ``None`` for the rest."""
    if not any(entry["file"] == options.image_name for entry in positions):
        return [None] * len(positions)
    image = Path(options.image)
    kind, segments = image_layout(image, vmm, Path(options.companion) if options.companion else None)
    addresses: list[int | None] = []
    size = image.stat().st_size
    with image.open("rb") as handle:
        for entry in positions:
            address = None
            offset = int(entry["file_offset"])
            page_start = offset & ~(PAGE_SIZE - 1)
            # A position past the image, or in a last page the file does not hold whole, is not read: it has no page to compare.
            if entry["file"] == options.image_name and kind != "unmapped" and page_start + PAGE_SIZE <= size:
                candidate = physical_address(kind, segments, offset)
                # The layout names the page; its bytes must equal the file's, which is a check of the layout, never a way to find another page.
                if candidate is not None and _read_exactly(handle, page_start, PAGE_SIZE) == _physical_page(vmm, candidate & ~(PAGE_SIZE - 1)):
                    address = candidate
            addresses.append(address)
    return addresses


def _row_of(entry: dict[str, Any], address: int | None, records: dict[int, dict[str, Any]], image_name: str, vmm: Any) -> dict[str, Any]:  # noqa: ANN401 -- memprocfs.Vmm
    base = {"file": entry["file"], "file_offset": entry["file_offset"], "physical_address": address}
    if entry["file"] != image_name:
        return {**base, **_NO_OWNER, "owner": "pagefile"}
    if address is None:
        return {**base, **_NO_OWNER, "owner": "unmapped"}
    row = _owner_row(address >> 12, records.get(address >> 12), vmm)
    virtual = row["virtual_address"]
    if virtual is not None:
        # The address of the string inside the owner's page, not the page start.
        row["virtual_address"] = int(virtual) + (address & (PAGE_SIZE - 1))
    return {**base, **row}


def owner(vmm: Any, options: argparse.Namespace) -> int:  # noqa: ANN401 -- memprocfs.Vmm
    """Print one JSON object per position of the strings file, in order (the module docstring)."""
    # Physical lines: str.splitlines would also split at the Unicode separators (U+2028) a file name may hold.
    with Path(options.strings).open(encoding="utf-8", newline="\n") as strings_file:
        positions = [json.loads(line) for line in strings_file if line.strip()]
    addresses = _physical_addresses(vmm, options, positions)
    frames = sorted({address >> 12 for address in addresses if address is not None})
    records: dict[int, dict[str, Any]] = {}
    for start in range(0, len(frames), 2000):
        records.update(vmm.maps.pfn(frames[start : start + 2000]))
    for entry, address in zip(positions, addresses, strict=True):
        print(json.dumps(_row_of(entry, address, records, options.image_name, vmm), sort_keys=False))
    return 0


def owner_main(argv: list[str]) -> int:
    separator = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(prog="memprocfs_driver owner")
    parser.add_argument("--strings", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--image-name", required=True)
    parser.add_argument("--companion", help="the VMware .vmss or .vmsn the worker chose and verified")
    options = parser.parse_args(argv[:separator])
    vmm = open_vmm(argv[separator + 1 :])
    try:
        return owner(vmm, options)
    finally:
        vmm.close()


def scan(vmm: Any, options: argparse.Namespace) -> int:  # noqa: ANN401 -- memprocfs.Vmm
    """Search for the rules and print each match of a rule as one JSON line; the exit code says whether the search ran."""
    target = vmm.process(options.pid) if options.pid is not None else vmm
    # Positional, as MemProcFS takes them: the rules (a list of files or sources) and the lowest and highest address (0: no bound).
    address_max = options.address_max or 0
    if options.pid is None and not address_max:
        # Physical memory reads a 0 upper bound as an empty range (0 bytes, 0 matches, and success), unlike a process, where 0 reads it all.
        # 2**64 - 1 does read it all, but takes far too long, so the bound is the end of the physical memory map (a list of ``[base, size]``).
        address_max = max(base + size for base, size in vmm.maps.memmap())
        if (options.address_min or 0) >= address_max:
            # Nothing lies in the range: no search is started, as MemProcFS refuses an upper bound at or below the lower one.
            return 0
    search = target.search_yara([options.rules], options.address_min or 0, address_max)
    # The result limit has to be set on the search before it starts: the binding of 5.19.4 reads the argument that would give it and ignores it.
    search.max_results = options.max_results
    search.start()
    results = search.result()
    if not search.is_completed_success and not results and not search.bytes_searched:
        print(RULES_NOT_LOADED, file=sys.stderr)
        return RULES_NOT_LOADED_EXIT
    for match in results:
        print(json.dumps(match, sort_keys=False))
    if not search.is_completed_success:
        print(f"memprocfs-driver: the search did not complete ({search.bytes_searched} bytes searched)", file=sys.stderr)
        return 1
    return 0


def scan_main(argv: list[str]) -> int:
    separator = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(prog="memprocfs_driver scan")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--max-results", type=int, required=True)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--address-min", type=int)
    parser.add_argument("--address-max", type=int)
    options = parser.parse_args(argv[:separator])

    vmm = open_vmm(argv[separator + 1 :])
    try:
        return scan(vmm, options)
    finally:
        vmm.close()


# --- vad-dump and pe-headers (ADR-0218) --------------------------------------------------------------------------------

#: How many pages one ``read_scatter`` asks for, and how many entries one ``vad_ex`` call asks for.
SCATTER_PAGES = 256
VAD_EX_ENTRIES = 4096
#: How many runs of absent pages a dump reports (docs/mcp/06-evidence-access.md, the dump's items); the rest are only counted.
MAX_ABSENT_RANGES = 64
#: The types of a VAD entry, as MemProcFS spells them with trailing blanks (``'     '`` is a private region), and the values ``vad_type`` takes.
PRIVATE_TYPE = "private"
_DEFAULT_PE_PARSE = Path(__file__).resolve().parents[1] / "tool_shared" / "pe_parse.py"


def load_pe_parse(path: Path = _DEFAULT_PE_PARSE) -> Any:  # noqa: ANN401 -- a module
    """The pure decisions of ``pe_headers``, from the file the Volatility plugin loads as well; this script imports nothing of the package."""
    name = "memprocfs_driver_pe_parse"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        msg = f"cannot load {path}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up by name
    spec.loader.exec_module(module)
    return module


def vad_type(entry: dict[str, Any]) -> str:
    """``private``, ``File``, ``Image`` or ``Pf`` (what MemProcFS prints, without its blanks; an unnamed type is a private region)."""
    return str(entry.get("type", "")).strip() or PRIVATE_TYPE


def absent_runs(readable: Iterable[bool]) -> tuple[int, list[dict[str, int]], int]:
    """``(absent pages, the first MAX_ABSENT_RANGES runs of them as {"offset", "pages"}, the number of runs left out)`` of a region's pages in order.

    ``offset`` is a byte offset in the file (a multiple of 4096); runs are merged, so no two are adjacent.
    """
    absent = 0
    runs = 0
    ranges: list[dict[str, int]] = []
    previous_absent = False
    for index, ok in enumerate(readable):
        if ok:
            previous_absent = False
            continue
        absent += 1
        if previous_absent:
            if ranges and len(ranges) == runs:
                ranges[-1]["pages"] += 1
        else:
            runs += 1
            if len(ranges) < MAX_ABSENT_RANGES:
                ranges.append({"offset": index * PAGE_SIZE, "pages": 1})
        previous_absent = True
    return absent, ranges, runs - len(ranges)


def read_pages(process: Any, addresses: list[int]) -> list[tuple[bytes, bool]]:  # noqa: ANN401 -- memprocfs.Process
    """``(data, readable)`` of each page address, in order: ``data`` is always 4096 bytes (zeros where MemProcFS could not read the page).

    ``readable`` is the per-page flag ``f`` of ``read_scatter``. MemProcFS 5.19.4 raises ``RuntimeError`` from ``read_scatter`` when no page of the call can
    be read (seen with one unreadable page), which says every one is absent; each page is then read on its own, so that a page is never taken as
    absent for a reason that is not its own.
    """
    try:
        by_address = {entry["va"]: entry for entry in process.memory.read_scatter(addresses, 0)}
    except RuntimeError:
        by_address = {}
        for address in addresses:
            data = process.memory.read(address, PAGE_SIZE)
            by_address[address] = {"data": data, "f": len(data) == PAGE_SIZE}
    pages = []
    for address in addresses:
        entry = by_address.get(address)
        data = bytes(entry["data"]) if entry is not None and entry.get("data") else b""
        readable = bool(entry is not None and entry.get("f")) and len(data) == PAGE_SIZE
        pages.append((data if len(data) == PAGE_SIZE else bytes(PAGE_SIZE), readable))
    return pages


def find_vad(process: Any, address: int) -> dict[str, Any] | None:  # noqa: ANN401 -- memprocfs.Process
    """The VAD of ``process`` that contains ``address``, or ``None`` when there is none or the process's VADs cannot be read (an exited process)."""
    try:
        vads = process.maps.vad()
    except Exception:  # noqa: BLE001 -- MemProcFS raises RuntimeError("Failed.") for a process whose VAD tree it cannot walk
        return None
    return next((entry for entry in vads if entry["start"] <= address <= entry["end"]), None)


def vad_dump(vmm: Any, options: argparse.Namespace) -> int:  # noqa: ANN401 -- memprocfs.Vmm
    """Write the region containing ``--address`` of ``--pid`` into ``--output-dir`` and print its row and page record (the module docstring)."""
    try:
        process = vmm.process(options.pid)
    except Exception:  # noqa: BLE001 -- an unknown pid raises
        return 0
    vad = find_vad(process, options.address)
    if vad is None:
        return 0
    start, end = vad["start"], vad["end"]
    size = end - start + 1
    if size > options.max_bytes:
        print(json.dumps({"too_large": size}))
        return 0
    name = f"pid.{options.pid}.vad.0x{start:x}-0x{end:x}.dmp"
    pages = -(-size // PAGE_SIZE)
    flags: list[bool] = []
    with (Path(options.output_dir) / name).open("wb") as sink:
        for first in range(0, pages, SCATTER_PAGES):
            addresses = [start + index * PAGE_SIZE for index in range(first, min(first + SCATTER_PAGES, pages))]
            for data, readable in read_pages(process, addresses):
                sink.write(data)
                flags.append(readable)
    absent, ranges, omitted = absent_runs(flags)
    row = {
        "pid": options.pid,
        "process_name": process.name,
        "region_start": start,
        "region_end": end,
        "protection": vad["protection"],
        "vad_type": vad_type(vad),
        "file_output": name,
    }
    coverage = {"file": name, "start": start, "end": end, "pages": pages, "absent_pages": absent, "ranges": ranges, "ranges_omitted": omitted}
    print(json.dumps({"row": row, "coverage": coverage}))
    return 0


def vad_dump_main(argv: list[str]) -> int:
    separator = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(prog="memprocfs_driver vad-dump")
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--address", type=int, required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--max-bytes", type=int, required=True)
    options = parser.parse_args(argv[:separator])
    vmm = open_vmm(argv[separator + 1 :])
    try:
        return vad_dump(vmm, options)
    finally:
        vmm.close()


def region_stretches(process: Any, vad: dict[str, Any]) -> list[tuple[int, int]]:  # noqa: ANN401 -- memprocfs.Process
    """The ``(offset, length)`` stretches of a region (from its start) whose pages ``read_scatter`` could read.

    The pages looked at are the ones ``vad_ex`` lists for the region, which MemProcFS enumerates from the VAD's own page table entries (a reserved range of
    terabytes lists none of its pages); a page it does not list is not read and is absent.
    """
    addresses: list[int] = []
    base, count = vad["cvadex-pages-base"], vad["cvadex-pages"]
    for first in range(0, count, VAD_EX_ENTRIES):
        addresses.extend(entry["va"] for entry in process.maps.vad_ex(base + first, min(VAD_EX_ENTRIES, count - first)))
    addresses = sorted(set(addresses))
    stretches: list[tuple[int, int]] = []
    for first in range(0, len(addresses), SCATTER_PAGES):
        chunk = addresses[first : first + SCATTER_PAGES]
        for address, (_data, readable) in zip(chunk, read_pages(process, chunk), strict=True):
            if not readable:
                continue
            offset = address - vad["start"]
            if stretches and stretches[-1][0] + stretches[-1][1] == offset:
                stretches[-1] = (stretches[-1][0], stretches[-1][1] + PAGE_SIZE)
            else:
                stretches.append((offset, PAGE_SIZE))
    return stretches


def count_regions(regions: Iterable[tuple[dict[str, Any], list[tuple[int, int]]]]) -> dict[str, Any]:
    """The coverage counts of one process: the keys the Volatility plugin writes (ADR-0212), over MemProcFS's regions.

    ``unbacked_executable`` counts the regions that have no file (a private region or a pagefile-backed one) and whose protection letters include ``x``.
    """
    unbacked = {"regions": 0, "first_page_absent": 0, "absent": 0}
    counts: dict[str, Any] = {"regions": 0, "regions_absent": 0, "pages_present": 0, "unbacked_executable": unbacked}
    for vad, stretches in regions:
        present = sum(length for _offset, length in stretches)
        counts["regions"] += 1
        counts["regions_absent"] += not present
        counts["pages_present"] += present // PAGE_SIZE
        if vad_type(vad) in {PRIVATE_TYPE, "Pf"} and vad["protection"][4:5] == "x":
            unbacked["regions"] += 1
            unbacked["first_page_absent"] += not stretches or stretches[0][0] != 0
            unbacked["absent"] += not present
    return counts


def pe_headers(vmm: Any, options: argparse.Namespace) -> int:  # noqa: ANN401 -- memprocfs.Vmm
    """Count what each given process's regions hold in memory, write the counts, then print one row per PE header (the module docstring)."""
    parse = load_pe_parse()
    entries: dict[int, dict[str, Any]] = {}
    surveyed: list[tuple[Any, list[tuple[dict[str, Any], list[tuple[int, int]]]]]] = []
    for pid in dict.fromkeys(options.pid):
        try:
            process = vmm.process(pid)
        except Exception:  # noqa: BLE001, S112 -- an unknown pid raises; it is reported in pids_not_found
            continue
        try:
            regions = [(vad, region_stretches(process, vad)) for vad in process.maps.vad()]
        except Exception:  # noqa: BLE001 -- the process's VADs cannot be walked (an exited process)
            entries[pid] = {"pid": pid, "process_name": process.name, "mapped": False}
            continue
        entries[pid] = {"pid": pid, "process_name": process.name, "mapped": True, **count_regions(regions)}
        surveyed.append((process, regions))
    document = {
        "processes": [entries[pid] for pid in dict.fromkeys(options.pid) if pid in entries],
        "pids_not_found": [pid for pid in dict.fromkeys(options.pid) if pid not in entries],
    }
    coverage_path = Path(options.coverage_file)
    temporary = Path(f"{coverage_path}.tmp")
    temporary.write_text(json.dumps(document), encoding="utf-8")
    temporary.replace(coverage_path)
    for process, regions in surveyed:
        for vad, stretches in regions:
            _print_headers(parse, process, vad, stretches)
    return 0


def _print_headers(parse: Any, process: Any, vad: dict[str, Any], stretches: list[tuple[int, int]]) -> None:  # noqa: ANN401 -- the loaded pe_parse module and memprocfs.Process
    start, size = vad["start"], vad["end"] - vad["start"] + 1

    def read_at(offset: int, length: int) -> bytes | None:
        if offset < 0 or offset + length > size:
            return None
        data = process.memory.read(start + offset, length)
        return bytes(data) if len(data) == length else None

    for offset, header, layout in parse.find_headers(read_at, stretches):
        stamp = dt.datetime.fromtimestamp(header.time_date_stamp, dt.UTC)
        row = {
            "pid": process.pid,
            "process_name": process.name,
            "region_start": start,
            "region_end": vad["end"],
            "protection": vad["protection"],
            "vad_type": vad_type(vad),
            "header_address": start + offset,
            "header_offset": offset,
            "machine": header.machine,
            "is_dll": header.is_dll,
            "is_dotnet": header.is_dotnet,
            "size_of_image": header.size_of_image,
            "file_layout_size": header.file_layout_size,
            "time_date_stamp": stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "time_date_stamp_unix_ms": header.time_date_stamp * 1000,
            "layout": layout,
        }
        print(json.dumps({"row": row}))


def pe_headers_main(argv: list[str]) -> int:
    separator = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(prog="memprocfs_driver pe-headers")
    parser.add_argument("--pid", type=int, action="append", required=True)
    parser.add_argument("--coverage-file", required=True)
    options = parser.parse_args(argv[:separator])
    vmm = open_vmm(argv[separator + 1 :])
    try:
        return pe_headers(vmm, options)
    finally:
        vmm.close()


def yara_library_present() -> bool:
    """Whether a YARA library MemProcFS loads at run time is in the ``memprocfs`` package directory (the wheel for Linux has none, ADR-0209).

    On Linux either ``vmmyara.so`` or ``vmmyara2.so``, which MemProcFS tries when the first cannot be loaded.
    """
    names = ("vmmyara.dll",) if sys.platform == "win32" else ("vmmyara.so", "vmmyara2.so")
    package = Path(str(distribution("memprocfs").locate_file("memprocfs")))
    return any((package / name).is_file() for name in names)


#: How much physical memory of a hibernation file is read at a time.
_HIBERNATION_CHUNK = 1024 * 1024


#: ``leechcore.h``: the version ``LcCreate`` accepts, the length of its device string, and what is asked of it. To be
#: checked against the header when the pinned MemProcFS version changes (docs/design/11-entrypoints.md「MemProcFSの導入」).
LC_CONFIG_VERSION = 0xC0FD0002
LC_MAX_PATH = 260
LC_CONFIG_PRINTF_ENABLED = 0x01
LC_OPT_CORE_ADDR_MAX = 0x1000000800000000


class LcConfig(ctypes.Structure):
    """``LC_CONFIG`` of ``leechcore.h`` (``DWORD`` and ``BOOL`` are 32 bits, ``QWORD`` 64)."""

    _fields_ = (
        ("dwVersion", ctypes.c_uint32),
        ("dwPrintfVerbosity", ctypes.c_uint32),
        ("szDevice", ctypes.c_char * LC_MAX_PATH),
        ("szRemote", ctypes.c_char * LC_MAX_PATH),
        ("pfn_printf_opt", ctypes.c_void_p),
        ("paMax", ctypes.c_uint64),
        ("fVolatile", ctypes.c_int32),
        ("fWritable", ctypes.c_int32),
        ("fRemote", ctypes.c_int32),
        ("fRemoteDisableCompress", ctypes.c_int32),
        ("szDeviceName", ctypes.c_char * LC_MAX_PATH),
    )


def _declare(library: Any) -> None:  # noqa: ANN401 -- ctypes.CDLL
    library.LcCreate.argtypes, library.LcCreate.restype = [ctypes.POINTER(LcConfig)], ctypes.c_void_p
    library.LcGetOption.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_uint64)]
    library.LcGetOption.restype = ctypes.c_int32
    library.LcRead.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint32, ctypes.c_void_p]
    library.LcRead.restype = ctypes.c_int32
    library.LcClose.argtypes, library.LcClose.restype = [ctypes.c_void_p], None


def hibernation_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="memprocfs_driver hibernation")
    parser.add_argument("--file", required=True)
    parser.add_argument("--read", action="store_true")
    options = parser.parse_args(argv)

    # What is written to standard output is memory, so whatever native code prints there goes to standard error instead.
    sys.stdout.flush()
    output = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    device = os.fsencode(f"hibr://file={options.file}")
    if len(device) >= LC_MAX_PATH:
        print(f"the device string is {len(device)} bytes, and LeechCore takes fewer than {LC_MAX_PATH}", file=sys.stderr)
        return 1
    library = load_leechcore()
    _declare(library)
    config = LcConfig(dwVersion=LC_CONFIG_VERSION, dwPrintfVerbosity=LC_CONFIG_PRINTF_ENABLED, szDevice=device)
    handle = library.LcCreate(ctypes.byref(config))
    if not handle:
        print("LeechCore could not open the file", file=sys.stderr)
        return 1
    try:
        highest = ctypes.c_uint64()
        if not library.LcGetOption(handle, LC_OPT_CORE_ADDR_MAX, ctypes.byref(highest)):
            print("LeechCore did not give the highest address", file=sys.stderr)
            return 1
        size = (highest.value + 0xFFF) & ~0xFFF
        if options.read:
            buffer = ctypes.create_string_buffer(_HIBERNATION_CHUNK)
            for address in range(0, size, _HIBERNATION_CHUNK):
                length = min(_HIBERNATION_CHUNK, size - address)
                # LcRead fails when a page cannot be read; it does not answer with zeros in its place.
                if not library.LcRead(handle, address, length, buffer):
                    print(f"LeechCore could not read {length} bytes at {address:#x}", file=sys.stderr)
                    return 1
                output.write(ctypes.string_at(buffer, length))
        else:
            output.write(f"{size}\n".encode("ascii"))
        output.flush()
    finally:
        library.LcClose(handle)
    return 0


#: How many page-table entries of a process one ``vad_ex`` asks for, and the page type of an entry that leads to the
#: compression store (``proto-tp`` says it for a shared page, through its prototype entry).
_ENTRY_BATCH = 8192
_STORE_PAGE_TYPE = "C"
#: Kept in step with the Runner's by a test.
STORE_PAGE_BYTES = 4096


def _store_entries(process: Any) -> Iterator[int]:  # noqa: ANN401 -- memprocfs.Process
    """The virtual addresses of the process's pages that are in the compression store.

    A ``vad_ex`` that gives nothing before the pages the VADs announce are listed raises: the rest of the process was not listed.
    """
    total = sum(vad["cvadex-pages"] for vad in process.maps.vad())
    offset = 0
    while offset < total:
        batch = process.maps.vad_ex(offset, min(_ENTRY_BATCH, total - offset))
        if not batch:
            msg = f"vad_ex gave nothing at page {offset} of {total}"
            raise RuntimeError(msg)
        for entry in batch:
            if _STORE_PAGE_TYPE in (entry["tp"], entry.get("proto-tp")):
                yield entry["va"]
        offset += len(batch)


def _is_store_process(process: Any) -> bool:  # noqa: ANN401 -- memprocfs.Process
    """The process that holds the compression store itself: a minimal process of System's, whose memory is the compressed blocks."""
    return process.name == "MemCompression" and process.ppid == 4  # noqa: PLR2004 -- System's pid


def _plain_name(name: str) -> str:
    """A process name that fits a field of the owners table: control characters become spaces."""
    return "".join(" " if unicodedata.category(character) == "Cc" else character for character in name)


def store_pages(vmm: Any, pages_path: Path, owners_path: Path) -> dict[str, Any]:  # noqa: ANN401, C901 -- one pass, a branch per way a page is not had
    """Write each distinct page of the compression store the processes lead to, and who holds it.

    Pages are written in the order first met. The owners table has a line ``<page offset>\\t<pid>\\t<virtual address>\\t<name>``
    per owner, in the order of those fields (docs/design/08-runner-contract.md「圧縮メモリのストア」). A page that cannot be read, or
    comes back as zeros (Windows keeps no zero page in the store), counts as unread; a process whose pages cannot be listed is
    named, with what had been read of it kept.
    """
    indexes: dict[bytes, int] = {}
    owners: list[set[tuple[int, int, str]]] = []
    candidates = unread = listed = 0
    unlisted: list[dict[str, Any]] = []
    with pages_path.open("wb") as pages:
        for process in vmm.process_list():
            if _is_store_process(process):
                continue
            pid, name = process.pid, _plain_name(process.name)
            entries = _store_entries(process)
            while True:
                try:
                    address = next(entries)
                except StopIteration:
                    listed += 1
                    break
                except Exception:  # noqa: BLE001 -- MemProcFS cannot build the VAD map of some processes
                    unlisted.append({"pid": pid, "name": name})
                    break
                candidates += 1
                try:
                    data = bytes(process.memory.read(address, STORE_PAGE_BYTES))
                except Exception:  # noqa: BLE001 -- MemProcFS raises a RuntimeError for a page it cannot read
                    data = b""
                if len(data) != STORE_PAGE_BYTES or not any(data):
                    unread += 1
                    continue
                digest = hashlib.sha256(data).digest()
                index = indexes.get(digest)
                if index is None:
                    index = indexes[digest] = len(owners)
                    owners.append(set())
                    # A failure to write (a full disk) is not a failure to list: it ends the run.
                    pages.write(data)
                owners[index].add((pid, address, name))
    with owners_path.open("w", encoding="utf-8", errors="replace", newline="\n") as table:
        for index, holders in enumerate(owners):
            for pid, address, name in sorted(holders):
                table.write(f"{index * STORE_PAGE_BYTES:020d}\t{pid}\t{address}\t{name}\n")
    return {"pages": len(owners), "candidates": candidates, "unread": unread, "listed": listed, "unlisted": unlisted}


def store_pages_main(argv: list[str]) -> int:
    separator = argv.index("--")
    parser = argparse.ArgumentParser(prog="memprocfs_driver store-pages")
    parser.add_argument("--pages", type=Path, required=True)
    parser.add_argument("--owners", type=Path, required=True)
    options = parser.parse_args(argv[:separator])

    vmm = open_vmm(argv[separator + 1 :])
    try:
        report = store_pages(vmm, options.pages, options.owners)
    finally:
        vmm.close()
    print(json.dumps(report, sort_keys=True))
    return 0


#: The subcommands, each given the arguments after its name; no name is the forensic-mode run.
SUBCOMMANDS = {
    "scan": scan_main,
    "owner": owner_main,
    "vad-dump": vad_dump_main,
    "pe-headers": pe_headers_main,
    "hibernation": hibernation_main,
    "store-pages": store_pages_main,
}


def _is_at_least_the_minimum(found: str) -> bool:
    """A pre-release or development release of the minimum itself comes before it."""
    parts = VERSION_PATTERN.fullmatch(found)
    if parts is None:
        return False
    release = tuple(int(number) for number in parts["release"].split("."))
    while release and release[-1] == 0:
        release = release[:-1]
    if release != POSIX_MINIMUM_VERSION:
        return release > POSIX_MINIMUM_VERSION
    return parts["pre"] is None and (parts["dev"] is None or parts["post"] is not None)


def refusal_of_shifted_times() -> str | None:
    """Why this ``memprocfs`` must not analyze here, or ``None`` (docs/design/08-runner-contract.md「起動」, ADR-0283).

    Outside Windows, releases before :data:`POSIX_MINIMUM_VERSION` convert times as local ones, so that the host's time zone
    shifts some of them without any sign in the output (ufrisk/MemProcFS#443).
    """
    found = version("memprocfs")
    if sys.platform == "win32" or _is_at_least_the_minimum(found):
        return None
    minimum = ".".join(map(str, POSIX_MINIMUM_VERSION))
    return (
        f"MemProcFS {found} shifts times by the host's time zone on this platform; {minimum} or later is required: "
        "run setup-tools install --tool memprocfs"
    )


def main(argv: list[str]) -> int:
    if argv == ["--version"]:
        # The first line is the version, which is how a runner reads it; the second says whether the YARA library is there.
        print(version("memprocfs"))
        print(f"{YARA_LIBRARY_KEY}: {'present' if yara_library_present() else 'absent'}")
        return 0
    if (refusal := refusal_of_shifted_times()) is not None:
        print(refusal, file=sys.stderr)
        return 1
    subcommand = SUBCOMMANDS.get(argv[0]) if argv else None
    if subcommand is not None:
        return subcommand(argv[1:])
    separator = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser(prog="memprocfs_driver")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--required", nargs="*", default=[])
    options = parser.parse_args(argv[:separator])
    memprocfs_args = argv[separator + 1 :]

    vmm = open_vmm(memprocfs_args)
    try:
        wait_for_forensic_mode(vmm)
        copied = copy_csvs(vmm, options.output_dir)
    finally:
        vmm.close()
    missing = sorted(set(options.required) - set(copied))
    if missing:
        print(f"forensic mode did not write {', '.join(missing)}", file=sys.stderr)
        return 1
    print(json.dumps({"memprocfs_version": version("memprocfs"), "csv": copied}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
