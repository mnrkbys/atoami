# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 plugin ``vad_absent.VadAbsent``: which pages of a memory region the process layer's mapping does not report readable.

This file runs inside the Volatility environment, which is loaded with ``-p <this directory>``, so it uses Volatility and the
standard library only and never imports ``atoami`` (docs/mcp/06-evidence-access.md「Volatilityによるファイルのダンプ」,
ADR-0217).

A ``windows.vadinfo.VadInfo`` dump writes the whole region and pads a page it cannot read with zeros, so the file cannot say which of
its zero pages were absent. A worker runs this plugin once after such a dump, with the dump's ``pid`` and ``address``, and reads the
JSON it writes to ``--coverage-file`` (a worker's option, never a request's): for the region that contains ``address``, the name
Volatility gave the dump file and the runs of 4096-byte pages, counted from the region's start, that the layer's mapping did not report.
Its figures are the mapping's, measured in a run of their own after the dump.

The counting is the functions at the top of the file. They take the stretches the mapping reported and know nothing of Volatility, so
they are checked with plain numbers standing in for a layer.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from volatility3.framework import exceptions, interfaces, renderers
from volatility3.framework.configuration import requirements
from volatility3.framework.renderers import format_hints
from volatility3.plugins.windows import pslist, vadinfo

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

vollog = logging.getLogger(__name__)

PAGE_SIZE = 0x1000
#: The most absent runs the sidecar lists; the rest are only counted (docs/mcp/06-evidence-access.md, the dump's items).
MAX_RANGES = 64


def absent_runs(pages: int, stretches: Iterable[tuple[int, int]], size: int | None = None) -> list[tuple[int, int]]:
    """The ``(first page, page count)`` runs, in order and merged, of a ``pages``-page region that no stretch covers whole.

    ``stretches`` are ``(byte offset, byte length)`` pieces of the region, in any order, that the mapping reported. A page counts as
    present only when a stretch covers all of its span in the region: a whole 4096 bytes, or for a short last page the bytes up to ``size``
    (the region's length, which defaults to ``pages`` whole pages).
    """
    end = pages * PAGE_SIZE if size is None else size
    covered: list[tuple[int, int]] = []
    for offset, length in sorted(stretches):
        first = max(-(-offset // PAGE_SIZE), 0)
        last = pages if offset + length >= end else min((offset + length) // PAGE_SIZE, pages)
        if first >= last:
            continue
        if covered and first <= covered[-1][1]:
            covered[-1] = (covered[-1][0], max(covered[-1][1], last))
        else:
            covered.append((first, last))
    runs: list[tuple[int, int]] = []
    cursor = 0
    for first, last in covered:
        if first > cursor:
            runs.append((cursor, first - cursor))
        cursor = last
    if cursor < pages:
        runs.append((cursor, pages - cursor))
    return runs


def summarise(file_name: str, start: int, end: int, stretches: Iterable[tuple[int, int]]) -> dict[str, Any]:
    """The sidecar entry of one dumped region: ``file``, its inclusive ``start``/``end``, ``pages``, ``absent_pages`` and the first runs.

    ``ranges`` are ``{"offset": <byte offset in the file, a multiple of 4096>, "pages": <count>}`` in file order, at most
    :data:`MAX_RANGES`; ``ranges_omitted`` is how many runs lie beyond them.
    """
    size = end - start + 1
    pages = -(-size // PAGE_SIZE)
    runs = absent_runs(pages, stretches, size)
    return {
        "file": file_name,
        "start": start,
        "end": end,
        "pages": pages,
        "absent_pages": sum(count for _first, count in runs),
        "ranges": [{"offset": first * PAGE_SIZE, "pages": count} for first, count in runs[:MAX_RANGES]],
        "ranges_omitted": max(len(runs) - MAX_RANGES, 0),
    }


class VadAbsent(interfaces.plugins.PluginInterface):
    """For the region of a process that contains an address, how many of its pages the layer's mapping does not report readable."""

    _required_framework_version = (2, 0, 0)
    _version = (1, 0, 0)

    @classmethod
    def get_requirements(cls) -> list:
        return [
            requirements.ModuleRequirement(name="kernel", description="Windows kernel", architectures=["Intel32", "Intel64"]),
            requirements.VersionRequirement(name="pslist", component=pslist.PsList, version=(3, 0, 0)),
            requirements.VersionRequirement(name="vadinfo", component=vadinfo.VadInfo, version=(2, 0, 0)),
            requirements.IntRequirement(name="pid", description="Process ID of the region"),
            requirements.IntRequirement(name="address", description="An address inside the region"),
            # The worker's, for the figures the dump's listing carries; a request never sets it.
            requirements.StringRequirement(name="coverage_file", description="File to write the absent pages to"),
        ]

    def run(self) -> renderers.TreeGrid:
        processes = pslist.PsList.list_processes(
            context=self.context,
            kernel_module_name=self.config["kernel"],
            filter_func=pslist.PsList.create_pid_filter([self.config["pid"]]),
        )
        entries = list(self._entries(processes))
        self._write(entries)
        return renderers.TreeGrid(
            [("file", str), ("start", format_hints.Hex), ("end", format_hints.Hex), ("pages", int), ("absent_pages", int)],
            iter([(0, (e["file"], format_hints.Hex(e["start"]), format_hints.Hex(e["end"]), e["pages"], e["absent_pages"])) for e in entries]),
        )

    def _entries(self, processes: Any) -> Iterator[dict[str, Any]]:  # noqa: ANN401 -- Volatility's process objects
        address = self.config["address"]
        for process in processes:
            try:
                layer = self.context.layers[process.add_process_layer()]
            except exceptions.InvalidAddressException:
                continue
            pid = process.UniqueProcessId
            for vad in vadinfo.VadInfo.list_vads(process, filter_func=lambda x: not (x.get_start() <= address <= x.get_end())):
                start, end = vad.get_start(), vad.get_end()
                name = f"pid.{pid}.vad.{start:#x}-{end:#x}.dmp"
                yield summarise(name, start, end, _readable_stretches(layer, start, end - start + 1))

    def _write(self, entries: list[dict[str, Any]]) -> None:
        """Write ``{"files": [...]}`` to ``--coverage-file`` (through a temporary file, so a reader never sees half of it)."""
        path = Path(self.config["coverage_file"])
        temporary = Path(f"{path}.tmp")
        temporary.write_text(json.dumps({"files": entries}), encoding="utf-8")
        temporary.replace(path)


def _readable_stretches(layer: Any, start: int, size: int) -> list[tuple[int, int]]:  # noqa: ANN401 -- a Volatility layer
    """The ``(offset, length)`` stretches of the region that the layer's mapping reports, merged where they touch."""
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
