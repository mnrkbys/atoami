# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Volatility 3 plugin ``paging_files.PagingFiles``: the kernel's paging-file table of a Windows image.

This file runs inside the Volatility environment, which is loaded with ``-p <this directory>``,
so it uses Volatility and the standard library only and never imports ``atoami``
(docs/design/08-runner-contract.md「ページファイルの表」).

``MiSystemPartition.Vp.PagingFile[16]`` (Windows 10 and later) or the global ``MmPagingFile[16]`` (Windows 7 to
8.1; the symbol decides, not the Windows version) holds one pointer to an ``_MMPAGING_FILE`` per page file. The
plugin prints a row for every non-NULL element -- its number, its full path (empty for the virtual store, which has no file) and
its size in pages -- and fails rather than print a table it could only partly read: a number taken from a
partial table could send another file's contents to a paged-out address.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from volatility3.framework import exceptions, interfaces, renderers
from volatility3.framework.configuration import requirements

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Elements of ``_MI_VISIBLE_PARTITION.PagingFile`` and of ``MmPagingFile``; the page-file number is 4 bits wide.
_TABLE_SIZE = 16


def _read_rows(kernel: Any) -> list[tuple[int, str, int]]:  # noqa: ANN401 -- a Volatility module
    """Every non-NULL element of the kernel's table as ``(number, name, size)``, or raise ``RuntimeError``."""
    try:
        try:
            address = kernel.get_symbol("MiSystemPartition").address
        except exceptions.SymbolError:
            address = kernel.get_symbol("MmPagingFile").address
            pointer_size = kernel.get_type("pointer").size
            subtype = kernel.get_type("_MMPAGING_FILE")
            table = [kernel.object("pointer", offset=address + index * pointer_size, subtype=subtype) for index in range(_TABLE_SIZE)]
        else:
            table = kernel.object("_MI_PARTITION", offset=address).Vp.PagingFile

        rows = []
        for index in range(_TABLE_SIZE):
            pointer = table[index]
            if not pointer:
                continue
            paging_file = pointer.dereference()
            rows.append((int(paging_file.PageFileNumber), paging_file.PageFileName.get_string(), int(paging_file.Size)))
    except (exceptions.SymbolError, exceptions.InvalidAddressException, AttributeError) as exc:
        msg = f"cannot read the kernel's paging-file table: {exc}"
        raise RuntimeError(msg) from exc
    return rows


class PagingFiles(interfaces.plugins.PluginInterface):
    """Lists the page files recorded in the kernel's paging-file table."""

    _required_framework_version = (2, 0, 0)
    _version = (1, 0, 0)

    @classmethod
    def get_requirements(cls) -> list:
        return [
            requirements.ModuleRequirement(
                name="kernel",
                description="Windows kernel",
                architectures=["Intel32", "Intel64"],
            ),
        ]

    def _generator(self) -> Iterator[tuple[int, tuple[int, str, int]]]:
        for row in _read_rows(self.context.modules[self.config["kernel"]]):
            yield 0, row

    def run(self) -> renderers.TreeGrid:
        return renderers.TreeGrid([("Number", int), ("Name", str), ("Size", int)], self._generator())
