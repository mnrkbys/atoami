# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 plugin ``pe_headers.PEHeaders``: the PE headers in the memory regions of given processes, and how each is laid out.

This file runs inside the Volatility environment, which is loaded with ``-p <this directory>``, so it uses Volatility and the
standard library only and never imports ``atoami`` (docs/mcp/06-evidence-access.md「対象とするプラグインと引数」,
ADR-0166).

Every region (VAD) of each given process is read and one row is written for each PE header in it, wherever in the region it
lies. A region is not left out for having a file: which header is suspicious is the investigator's judgment, made from the row.
A page that is not in memory is skipped and the scan goes on; a header whose first page is not in memory is not found.

Before the first row, the plugin counts, for each given process, how much of its memory the layer's mapping reports as present, and
writes the counts as JSON to the file named by ``--coverage-file`` (a worker's option, never a request's). They are the figures the
result's ``coverage`` shows (docs/mcp/06-evidence-access.md「対象とするプラグインと引数」, ADR-0212): counts of mapped pages, not of pages
the scan read, so a job cut short still has all of them.

The decisions -- what a header is, and how a module is laid out -- are the functions at the top of the file. They read bytes
through a ``read_at(offset, length)`` function -- the ``length`` bytes at ``offset`` from the start of the region, or ``None``
when any of them is not in memory or lies past the region's end -- and know nothing of Volatility, so they are checked with a byte string standing in
for a region.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from volatility3.framework import exceptions, interfaces, renderers
from volatility3.framework.configuration import requirements
from volatility3.framework.objects import utility
from volatility3.framework.renderers import format_hints
from volatility3.plugins.windows import pslist, vadinfo

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

vollog = logging.getLogger(__name__)


def _load_pe_parse() -> Any:  # noqa: ANN401 -- a module
    """The decisions, from ``tool_shared/pe_parse.py``, loaded by path: this file runs in Volatility's environment and imports nothing of this package."""
    path = Path(__file__).resolve().parents[1] / "tool_shared" / "pe_parse.py"
    name = "pe_headers_pe_parse"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        msg = f"cannot load {path}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # a dataclass looks its module up by name
    spec.loader.exec_module(module)
    return module


_PARSE = _load_pe_parse()
MAX_LFANEW, MAX_SECTIONS, LAYOUT_PROBE_BYTES, SECTION_HEADER_SIZE, SCAN_CHUNK = (
    _PARSE.MAX_LFANEW,
    _PARSE.MAX_SECTIONS,
    _PARSE.LAYOUT_PROBE_BYTES,
    _PARSE.SECTION_HEADER_SIZE,
    _PARSE.SCAN_CHUNK,
)
PEHeader, parse_header, layout_of, find_headers = _PARSE.PEHeader, _PARSE.parse_header, _PARSE.layout_of, _PARSE.find_headers
PAGE_SIZE = 0x1000


@dataclass(frozen=True, slots=True)
class Region:
    """One region (VAD) of a process: where it lies, what Volatility says of it, and the stretches of it that are in memory."""

    start: int
    end: int
    #: The ``(offset, length)`` stretches of the region that the layer's mapping reports in memory.
    stretches: list[tuple[int, int]]
    protection: str
    #: The VAD itself, for what only a row shows (``get_private_memory``): reading it can raise for a VAD whose metadata is not in memory, so it waits for a row.
    vad: Any
    #: The path Volatility reports, or ``None`` when it reports none (``MMVAD.get_file_name()`` returns "not applicable" both when
    #: there is no path and when the file's metadata cannot be read, so ``None`` does not prove there is no file).
    file: str | None

    @property
    def size(self) -> int:
        return self.end - self.start + 1


def count_regions(regions: Iterable[Region]) -> dict[str, Any]:
    """The coverage counts of one process's regions: how many regions and pages are in memory, and the same for those that may hold injected code.

    ``regions_absent`` is the regions with no page in memory; ``pages_present`` the 4096-byte pages the mapping reports in memory.
    ``unbacked_executable`` counts only the regions where Volatility reports no file name (none, or an empty one: IR03 has four such regions) and the
    protection includes execute (the same classification as ``vadinfo``'s columns give): ``first_page_absent`` those whose first page is not in memory, ``absent`` those with no
    page in memory. A ratio over all regions is not reported: reserved ranges hold almost all the pages (ADR-0212).
    """
    unbacked = {"regions": 0, "first_page_absent": 0, "absent": 0}
    counts: dict[str, Any] = {"regions": 0, "regions_absent": 0, "pages_present": 0, "unbacked_executable": unbacked}
    for region in regions:
        present = sum(length for _offset, length in region.stretches)
        first_absent = not region.stretches or region.stretches[0][0] != 0
        counts["regions"] += 1
        counts["regions_absent"] += not present
        counts["pages_present"] += present // PAGE_SIZE
        if not region.file and "EXECUTE" in region.protection:
            unbacked["regions"] += 1
            unbacked["first_page_absent"] += first_absent
            unbacked["absent"] += not present
    return counts


class PEHeaders(interfaces.plugins.PluginInterface):
    """Finds the PE headers in the memory regions of the given processes and says how each module is laid out."""

    _required_framework_version = (2, 4, 0)
    _version = (1, 2, 0)

    @classmethod
    def get_requirements(cls) -> list:
        return [
            requirements.ModuleRequirement(name="kernel", description="Windows kernel", architectures=["Intel32", "Intel64"]),
            requirements.VersionRequirement(name="pslist", component=pslist.PsList, version=(3, 0, 0)),
            requirements.VersionRequirement(name="vadinfo", component=vadinfo.VadInfo, version=(2, 0, 0)),
            # Not optional: scanning every process is not offered (docs/mcp/06-evidence-access.md).
            requirements.ListRequirement(name="pid", element_type=int, description="Process ID to scan"),
            # The worker's, for the coverage the result carries; a request never sets it (docs/mcp/06-evidence-access.md).
            requirements.StringRequirement(name="coverage_file", description="File to write the coverage counts to", optional=True),
        ]

    def run(self) -> renderers.TreeGrid:
        processes = pslist.PsList.list_processes(
            context=self.context,
            kernel_module_name=self.config["kernel"],
            filter_func=pslist.PsList.create_pid_filter(self.config["pid"]),
        )
        return renderers.TreeGrid(
            [
                ("pid", int),
                ("process_name", str),
                ("region_start", format_hints.Hex),
                ("region_end", format_hints.Hex),
                ("protection", str),
                ("private_memory", int),
                ("file", str),
                ("header_address", format_hints.Hex),
                ("header_offset", int),
                ("machine", format_hints.Hex),
                ("is_dll", bool),
                ("is_dotnet", bool),
                ("size_of_image", int),
                ("file_layout_size", int),
                ("time_date_stamp", datetime.datetime),
                ("layout", str),
            ],
            self._generator(processes),
        )

    def _generator(self, processes: Any) -> Iterator[tuple[int, tuple[Any, ...]]]:  # noqa: ANN401 -- Volatility's process objects
        surveyed = self._survey(processes)
        for pid, name, layer, regions in surveyed:
            for region in regions:
                yield from self._rows_of(pid, name, layer, region)

    def _survey(self, processes: Any) -> list[tuple[int, str, Any, list[Region]]]:  # noqa: ANN401 -- Volatility's process objects
        """Map every region of every found process once, write the coverage, and return what the scan reads (ADR-0212).

        The coverage is written before any row, so it exists whenever the plugin finishes, however early the caller stops reading rows.
        """
        kernel = self.context.modules[self.config["kernel"]]
        protect_values = vadinfo.VadInfo.protect_values(self.context, kernel.layer_name, kernel.symbol_table_name)
        surveyed: list[tuple[int, str, Any, list[Region]]] = []
        names: dict[int, str] = {}
        regions_by_pid: dict[int, list[Region]] = {}
        for process in processes:
            pid = int(process.UniqueProcessId)
            name = utility.array_to_string(process.ImageFileName)
            names.setdefault(pid, name)
            try:
                layer = self.context.layers[process.add_process_layer()]
            except exceptions.InvalidAddressException:
                continue
            regions = [region_of(layer, vad, protect_values) for vad in vadinfo.VadInfo.list_vads(process)]
            surveyed.append((pid, name, layer, regions))
            regions_by_pid.setdefault(pid, []).extend(regions)
        entries = {
            pid: {"pid": pid, "process_name": name, "mapped": True, **count_regions(regions_by_pid[pid])}
            if pid in regions_by_pid
            else {"pid": pid, "process_name": name, "mapped": False}
            for pid, name in names.items()
        }
        self._write_coverage(entries)
        return surveyed

    def _write_coverage(self, entries: dict[int, dict[str, Any]]) -> None:
        """Write ``{"processes": [...], "pids_not_found": [...]}`` to ``--coverage-file``, if one was given; the pids keep the order they were first given in."""
        path = self.config.get("coverage_file")
        if not path:
            return
        requested = list(dict.fromkeys(self.config["pid"]))
        document = {
            "processes": [entries[pid] for pid in requested if pid in entries],
            "pids_not_found": [pid for pid in requested if pid not in entries],
        }
        temporary = Path(f"{path}.tmp")
        temporary.write_text(json.dumps(document), encoding="utf-8")
        temporary.replace(path)

    @staticmethod
    def _rows_of_region(pid: int, name: str, layer: Any, vad: Any, protect_values: Any) -> Iterator[tuple[int, tuple[Any, ...]]]:  # noqa: ANN401 -- Volatility objects
        """The rows of one region of the VAD ``vad``; the whole scan goes through :meth:`_rows_of` with the regions of :meth:`_survey`."""
        yield from PEHeaders._rows_of(pid, name, layer, region_of(layer, vad, protect_values))

    @staticmethod
    def _rows_of(pid: int, name: str, layer: Any, region: Region) -> Iterator[tuple[int, tuple[Any, ...]]]:  # noqa: ANN401 -- a Volatility layer
        if not region.stretches:
            return
        start, size = region.start, region.size
        absent = renderers.NotApplicableValue

        def read_at(offset: int, length: int) -> bytes | None:
            if offset < 0 or offset + length > size:
                return None
            try:
                return layer.read(start + offset, length, pad=False)
            except exceptions.InvalidAddressException:
                return None

        private: int | None = None
        for offset, header, layout in find_headers(read_at, region.stretches):
            if private is None:
                private = region.vad.get_private_memory()
            stamp = datetime.datetime.fromtimestamp(header.time_date_stamp, datetime.UTC)
            yield (
                0,
                (
                    pid,
                    name,
                    format_hints.Hex(start),
                    format_hints.Hex(region.end),
                    region.protection,
                    private,
                    region.file if region.file is not None else absent(),
                    format_hints.Hex(start + offset),
                    offset,
                    format_hints.Hex(header.machine),
                    header.is_dll,
                    header.is_dotnet,
                    header.size_of_image,
                    header.file_layout_size if header.file_layout_size is not None else absent(),
                    stamp,
                    layout,
                ),
            )


def region_of(layer: Any, vad: Any, protect_values: Any) -> Region:  # noqa: ANN401 -- Volatility objects
    """The :class:`Region` of a VAD: its bounds, protection, private flag and file name, and the stretches the layer maps as in memory."""
    start, end = vad.get_start(), vad.get_end()
    file = vad.get_file_name()
    stretches = _readable_stretches(layer, start, end - start + 1)
    return Region(
        start=start,
        end=end,
        stretches=stretches,
        protection=vad.get_protection(protect_values, vadinfo.winnt_protections),
        vad=vad,
        file=file if isinstance(file, str) else None,
    )


def _readable_stretches(layer: Any, start: int, size: int) -> list[tuple[int, int]]:  # noqa: ANN401 -- a Volatility layer
    """The ``(offset, length)`` stretches of the region that are in memory, as the layer's own mapping says.

    Only these are read, so a region of terabytes that is mostly not present costs what its present pages cost.
    """
    stretches: list[tuple[int, int]] = []
    try:
        for virtual, length, _mapped, _mapped_length, _lower in layer.mapping(start, size, ignore_errors=True):
            offset = int(virtual) - start
            if stretches and stretches[-1][0] + stretches[-1][1] == offset:
                stretches[-1] = (stretches[-1][0], stretches[-1][1] + int(length))
            else:
                stretches.append((offset, int(length)))
    except exceptions.InvalidAddressException:
        return stretches
    return stretches
