# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 plugin ``string_mappings.StringMappings``: which process owns the string found at a position of a file.

This file runs inside the Volatility environment, which is loaded with ``-p <this directory>``, so it uses Volatility and the
standard library only and never imports ``atoami`` (docs/mcp/06-evidence-access.md「対象とするプラグインと引数」).

It replaces ``windows.strings.Strings``, which in Volatility 2.28.2 builds the reverse map of a process by virtual address and
registers only the first page of each run, so every string comes back ``FREE MEMORY`` (ADR-0085). The input is a JSON Lines file
of ``{"file": ..., "file_offset": ...}``: the position alone decides the answer, so the string itself is not passed.

For each position of the main image the file offset is turned into a physical address through the mapping of the lowest
translating layer (VMware, LiME, ELF core, crash dump; a raw image has none and its offsets already are physical addresses).
A position in any other file (a page file), or in no segment of the image, has no physical address. The physical page is then
looked up in the kernel layer and in each process layer -- only the pages asked for, every page of every run -- and one row is
written for each place it is mapped (with ``page_size``, the size of what the entry maps: 4 KiB, 2 MiB or 1 GiB),
or one row without an owner when it is mapped nowhere.

On 64-bit Windows layers (``WindowsIntel32e``) the places are found by reading the page tables once instead of asking ``mapping()`` of
every layer (:class:`_TableWalker`, ADR-0202): ``mapping()`` translates every page of every layer one at a time in Python, which took minutes
to half an hour on an ordinary image. Any other layer keeps the ``mapping()`` method.
"""

from __future__ import annotations

import json
import struct
from bisect import bisect_left, bisect_right
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse

from volatility3.framework import exceptions, interfaces, renderers
from volatility3.framework.configuration import requirements
from volatility3.framework.layers import intel, linear, resources
from volatility3.framework.renderers import format_hints
from volatility3.plugins.windows import pslist

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

PAGE_SHIFT = 12
PAGE_MASK = (1 << PAGE_SHIFT) - 1

#: ``(file_offset, size, physical_address)`` of one contiguous stretch of the main image.
Segment = tuple[int, int, int]


def segments_by_file_offset(mapping: Iterable[tuple[int, int, int, int, str]]) -> list[Segment]:
    """The stretches of a translating layer, sorted by where they start in the file.

    ``mapping`` is what ``layer.mapping()`` yields: ``(physical_offset, length, file_offset, mapped_length, layer)``.
    """
    return sorted((int(file_offset), int(length), int(physical)) for physical, length, file_offset, _mapped, _layer in mapping)


def physical_address(segments: list[Segment] | None, file_offset: int) -> int | None:
    """The physical address of ``file_offset``, or ``None`` when no stretch of the image holds it.

    ``segments is None`` is a layer that does not translate (a raw image): the offset is the address.
    """
    if segments is None:
        return file_offset
    index = bisect_right(segments, (file_offset, float("inf"), 0)) - 1
    if index < 0:
        return None
    start, size, physical = segments[index]
    return physical + (file_offset - start) if file_offset < start + size else None


def owners_of_pages(runs: Iterable[tuple[int, int, int]], wanted_pages: list[int]) -> dict[int, list[tuple[int, int]]]:
    """For each wanted physical page, ``(virtual address of its start, size of the run)`` in every place a run maps it.

    ``runs`` are ``(virtual_address, physical_address, size)`` and ``wanted_pages`` is sorted. Every page of a run counts, not
    only its first, and a page that no run covers is absent from the result. The size is the length of one translation as ``_mapping()`` reports it (the chunks ``mapping()`` joins):
    4 KiB for a page, 2 MiB or 1 GiB for an entry that maps a large page.
    """
    found: dict[int, list[tuple[int, int]]] = {}
    for virtual, physical, size in runs:
        if size <= 0:
            continue
        first, last = physical >> PAGE_SHIFT, (physical + size - 1) >> PAGE_SHIFT
        index = bisect_left(wanted_pages, first)
        while index < len(wanted_pages) and wanted_pages[index] <= last:
            page = wanted_pages[index]
            found.setdefault(page, []).append((virtual + ((page << PAGE_SHIFT) - physical), size))
            index += 1
    return found


class _TableWalker:
    """Finds where wanted physical pages are mapped in 64-bit Windows page tables, reading each table page once per level (ADR-0202).

    It applies the rules ``WindowsIntel32e`` applies in ``_translate_entry``, ``_translate`` and ``_mapping``, so that its answer is the one
    ``mapping()`` gives: an entry is valid when it is present, or in transition and not a prototype; a table that cannot be read, or whose entries
    are all the same, is invalid; a chunk counts only when the physical layer reports all of it valid; a large page is the entry with the PAT bit
    cleared (not aligned) and a linear run from the chunk's first virtual address; an entry that points into the page file is not valid at all.
    The sizes and masks come from the layer, which is any ``WindowsIntel32e`` (the kernel's or a process's) of the same physical layer.
    """

    def __init__(self, layer: Any, physical: Any, wanted: list[int]) -> None:  # noqa: ANN401 -- Volatility layers
        self._physical = physical
        self._wanted = wanted  # sorted
        self._wanted_set = frozenset(wanted)
        self._page_shift = int(layer.page_shift)
        self._page_size = int(layer.page_size)
        # The table's entry number and format come from the layer: 512 entries of 8 bytes for every 64-bit layer.
        entry_format = layer._entry_format  # noqa: SLF001 -- the layer's own constants are what the walk must apply (ADR-0202)
        self._entries = struct.Struct(f"<{self._page_size // struct.calcsize(entry_format)}{entry_format[1:]}")
        self._pfn_mask = ((1 << layer._maxphyaddr) - 1) & ~(self._page_size - 1)  # noqa: SLF001 -- see above
        self._pse, self._pat_large = int(layer._PAGE_PSE), int(layer._PAGE_PAT_LARGE)  # noqa: SLF001 -- see above
        structure = list(layer.structure)
        # The virtual address bit each level's index starts at, and whether an entry of that level may be a large page.
        self._shifts, self._large = [], []
        position = int(layer._maxvirtaddr)  # noqa: SLF001 -- see above
        for _name, size, large in structure:
            position -= int(size)
            self._shifts.append(position)
            self._large.append(bool(large))
        self._last = len(structure) - 1
        #: ``(level, table address) -> [(virtual address relative to the table, wanted page, size of the mapping)]``, shared by every process.
        self._cache: dict[tuple[int, int], list[tuple[int, int, int]]] = {}

    @staticmethod
    def _valid(entry: int) -> bool:
        """``WindowsMixin._page_is_valid``: present, or in transition (bit 11) and not a prototype (bit 10)."""
        return bool((entry & 1) or ((entry & (1 << 11)) and not entry & (1 << 10)))

    def owners(self, page_map_offset: int) -> dict[int, list[tuple[int, int]]]:
        """``wanted page -> [(virtual address of its start, size of the mapping)]`` for the page tables that start at ``page_map_offset``, ascending."""
        found: dict[int, list[tuple[int, int]]] = {}
        for virtual, page, size in self._scan(0, page_map_offset & self._pfn_mask):
            found.setdefault(page, []).append((virtual, size))
        return found

    def _scan(self, level: int, table: int) -> list[tuple[int, int, int]]:
        key = (level, table)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        # The result is filled in below and shared under this key by every walk that reaches the same table at the same level.
        found: list[tuple[int, int, int]] = []
        self._cache[key] = found
        try:
            data = self._physical.read(table, self._page_size)
        except exceptions.InvalidAddressException:
            return found  # a table page the physical layer cannot give is dropped with everything below it
        entries = self._entries.unpack(data)
        if entries.count(entries[0]) == len(entries):
            return found  # Volatility treats a table of identical entries as no table
        if level == self._last:
            self._scan_page_table(found, entries)
        else:
            self._scan_upper_table(found, level, entries)
            found.sort()
        return found

    def _scan_page_table(self, found: list[tuple[int, int, int]], entries: tuple[int, ...]) -> None:
        """The last level: its entries map 4 KiB pages, so the frames are compared with the wanted ones, as a set, before any entry is looked at."""
        frames = [(entry & self._pfn_mask) >> self._page_shift for entry in entries]
        if self._wanted_set.isdisjoint(frames):
            return  # none of the 512 frames is asked for
        shift = self._shifts[self._last]
        for index, entry in enumerate(entries):
            frame = frames[index]
            # The chunk of a 4 KiB page counts only when the physical layer holds all of it.
            if frame in self._wanted_set and self._valid(entry) and self._physical.is_valid(frame << self._page_shift, self._page_size):
                found.append((index << shift, frame, self._page_size))

    def _scan_upper_table(self, found: list[tuple[int, int, int]], level: int, entries: tuple[int, ...]) -> None:
        """An upper level: each valid entry is a large page or points to the next table; none is skipped for the frame it names."""
        shift = self._shifts[level]
        for index, entry in enumerate(entries):
            if not self._valid(entry):
                continue
            if self._large[level] and entry & self._pse:
                self._large_page(found, index << shift, (entry & ~self._pat_large) & self._pfn_mask, 1 << shift)
                continue
            found.extend(((index << shift) + relative, page, size) for relative, page, size in self._scan(level + 1, entry & self._pfn_mask))

    def _large_page(self, found: list[tuple[int, int, int]], virtual: int, base: int, size: int) -> None:
        """A 2 MiB or 1 GiB page: a linear run from ``virtual`` to ``base``, counted only if the physical layer holds the whole chunk."""
        if not self._physical.is_valid(base, size):
            return
        first, last = base >> self._page_shift, (base + size - 1) >> self._page_shift
        index = bisect_left(self._wanted, first)
        while index < len(self._wanted) and self._wanted[index] <= last:
            page = self._wanted[index]
            found.append((virtual + ((page - first) << self._page_shift), page, size))
            index += 1


def _read_positions(path: str) -> list[tuple[str, int]]:
    """The ``(file, file_offset)`` pairs of the strings file, in the order given."""
    positions = []
    with resources.ResourceAccessor().open(path, "rb") as handle:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                file, offset = entry["file"], entry["file_offset"]
            except (ValueError, KeyError, TypeError) as exc:
                msg = f"strings file line {number} is not a position: {exc}"
                raise ValueError(msg) from exc
            if not isinstance(file, str) or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
                msg = f"strings file line {number} is not a position"
                raise ValueError(msg)
            positions.append((file, offset))
    return positions


def _base_file_name(context: Any, layer: Any) -> str | None:  # noqa: ANN401 -- Volatility layers
    """The file name of the layer stack's lowest layer, which is the main image.

    A layer's ``location`` is the URI the command line was turned into, with a space, a ``%`` and a non-ASCII character
    percent-encoded; the name is taken from the decoded path, as the file is named in the ``memory_dir``.
    """
    while layer.dependencies:
        layer = context.layers[layer.dependencies[0]]
    location = getattr(layer, "location", None)
    if not isinstance(location, str):
        return None
    path = unquote(urlparse(location).path) if "://" in location or location.startswith("file:") else location
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _runs(layer: Any, physical_name: str) -> Iterator[tuple[int, int, int]]:  # noqa: ANN401 -- a Volatility layer
    """``(virtual_address, physical_address, size)`` of each stretch of a linearly mapped layer that lies in physical memory.

    A stretch whose backing layer is another one (a page file's swap layer) holds an offset into that file, not a physical
    address, so it is not a place a physical page is mapped.
    """
    if isinstance(layer, linear.LinearlyMappedLayer):
        # ``mapping()`` joins consecutive pages into one run, so its length is not the size of what an entry maps; ``_mapping()`` is what it is built
        # from and gives one chunk per translation, whose length is the page size (4 KiB, 2 MiB or 1 GiB). A layer without it keeps ``mapping()``.
        source = getattr(layer, "_mapping", layer.mapping)
        for virtual, _length, physical, size, lower in source(0, layer.maximum_address + 1, ignore_errors=True):
            if lower == physical_name:
                yield int(virtual), int(physical), int(size)


class StringMappings(interfaces.plugins.PluginInterface):
    """Maps the strings found at given positions of a memory image to the kernel and the processes that map their pages."""

    _required_framework_version = (2, 0, 0)
    _version = (1, 0, 0)

    @classmethod
    def get_requirements(cls) -> list:
        return [
            requirements.ModuleRequirement(name="kernel", description="Windows kernel", architectures=["Intel32", "Intel64"]),
            requirements.VersionRequirement(name="pslist", component=pslist.PsList, version=(3, 0, 0)),
            requirements.ListRequirement(
                name="pid", element_type=int, description="Process ID to include (all other processes are excluded)", optional=True
            ),
            requirements.URIRequirement(name="strings_file", description="JSON Lines of {file, file_offset}"),
        ]

    def run(self) -> renderers.TreeGrid:
        return renderers.TreeGrid(
            [
                ("file", str),
                ("file_offset", int),
                ("physical_address", format_hints.Hex),
                ("owner", str),
                ("pid", int),
                ("process_name", str),
                ("virtual_address", format_hints.Hex),
                ("page_size", int),
            ],
            self._generator(),
        )

    def _generator(self) -> Iterator[tuple[int, tuple[Any, ...]]]:
        absent = renderers.NotApplicableValue
        positions = _read_positions(self.config["strings_file"])
        kernel = self.context.modules[self.config["kernel"]]
        kernel_layer = self.context.layers[kernel.layer_name]
        physical_layer = self.context.layers[kernel_layer.config["memory_layer"]]
        image = _base_file_name(self.context, physical_layer)
        segments = (
            segments_by_file_offset(physical_layer.mapping(0, physical_layer.maximum_address + 1, ignore_errors=True))
            if isinstance(physical_layer, linear.LinearlyMappedLayer)
            else None
        )

        # Only the main image's positions have a physical address; the rest keep None and answer with one row without an owner.
        addresses = [physical_address(segments, offset) if file == image else None for file, offset in positions]
        wanted = sorted({address >> PAGE_SHIFT for address in addresses if address is not None})
        owners = self._owners(kernel_layer, kernel_layer.config["memory_layer"], wanted)

        for (file, offset), address in zip(positions, addresses, strict=True):
            places = owners.get(address >> PAGE_SHIFT, []) if address is not None else []
            if address is None or not places:
                yield (
                    0,
                    (file, offset, format_hints.Hex(address) if address is not None else absent(), absent(), absent(), absent(), absent(), absent()),
                )
                continue
            for owner, pid, name, page_virtual, size in places:
                virtual = format_hints.Hex(page_virtual + (address & PAGE_MASK))
                yield (
                    0,
                    (
                        file,
                        offset,
                        format_hints.Hex(address),
                        owner,
                        pid if pid is not None else absent(),
                        name if name is not None else absent(),
                        virtual,
                        size,
                    ),
                )

    def _owners(self, kernel_layer: Any, physical_name: str, wanted: list[int]) -> dict[int, list[tuple[str, int | None, str | None, int, int]]]:  # noqa: ANN401 -- a Volatility layer
        """``page -> [(owner, pid, process name, virtual address of the page, size of the mapping)]``: the kernel first, then each process by pid."""
        found: dict[int, list[tuple[str, int | None, str | None, int, int]]] = {}
        if not wanted:
            return found
        # A 64-bit Windows layer is read by walking its page tables (the tables are shared between the layers, so each is read once); any other
        # layer is asked for its mapping() (ADR-0202).
        walker = _TableWalker(kernel_layer, self.context.layers[physical_name], wanted) if isinstance(kernel_layer, intel.WindowsIntel32e) else None

        def places(layer: Any) -> dict[int, list[tuple[int, int]]]:  # noqa: ANN401 -- a Volatility layer
            if walker is not None and isinstance(layer, intel.WindowsIntel32e):
                return walker.owners(layer.config["page_map_offset"])
            return owners_of_pages(_runs(layer, physical_name), wanted)

        for page, mappings in places(kernel_layer).items():
            found.setdefault(page, []).extend(("kernel", None, None, virtual, size) for virtual, size in mappings)
        pid_filter = pslist.PsList.create_pid_filter(self.config.get("pid"))
        processes = sorted(
            pslist.PsList.list_processes(context=self.context, kernel_module_name=self.config["kernel"], filter_func=pid_filter),
            key=lambda process: int(process.UniqueProcessId),
        )
        for process in processes:
            try:
                layer = self.context.layers[process.add_process_layer()]
                pid = int(process.UniqueProcessId)
                name = process.ImageFileName.cast("string", max_length=process.ImageFileName.vol.count, errors="replace")
                hits = places(layer)
            except exceptions.InvalidAddressException:
                continue
            for page, mappings in hits.items():
                found.setdefault(page, []).extend(("process", pid, name, virtual, size) for virtual, size in mappings)
        return found
