# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``paging_files.PagingFiles`` plugin inside the pinned Volatility environment (docs/design/14-quality-and-ops.md 14.20 PGF-009).

It runs in Volatility's own virtual environment, so these tests start that environment's Python. They are skipped, and
say so, when it cannot be found: set ``ATOAMI_VOLATILITY_PYTHON`` to its interpreter, or install it where
``setup-tools`` puts it (``tools/volatility3/venv``). Reading a real table needs a memory image (PGF-020, by hand).
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from atoami.runners.memory.volatility import PAGING_FILES_PLUGIN, PLUGIN_DIR

_CANDIDATES = (
    Path("tools/volatility3/venv/bin/python"),
    Path("tools/volatility3/venv/Scripts/python.exe"),
)


def _volatility_python() -> Path | None:
    configured = os.environ.get("ATOAMI_VOLATILITY_PYTHON")
    candidates = (Path(configured),) if configured else _CANDIDATES
    return next((path for path in candidates if path.is_file()), None)


pytestmark = pytest.mark.skipif(
    _volatility_python() is None,
    reason="the pinned Volatility environment is not installed (set ATOAMI_VOLATILITY_PYTHON to run the paging-file plugin test)",
)

_SCRIPT = textwrap.dedent(
    """
    import json, sys

    from volatility3 import framework, plugins

    framework.require_interface_version(2, 0, 0)
    plugins.__path__ = framework.constants.PLUGINS_PATH + [sys.argv[1]]
    failures = framework.import_files(plugins, True)
    plugin = framework.list_plugins()[sys.argv[2]]

    grid = plugin.run(object.__new__(plugin))
    print(json.dumps({
        "columns": [[column.name, column.type.__name__] for column in grid.columns],
        "failures": [str(failure) for failure in failures],
        "package-imported": any(name.startswith("atoami") for name in sys.modules),
    }))
    """,
)


def _load() -> dict[str, object]:
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _SCRIPT, str(PLUGIN_DIR), PAGING_FILES_PLUGIN],
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    return json.loads(completed.stdout.splitlines()[-1])


def test_the_plugin_is_loaded_from_the_plugin_directory_and_declares_number_name_and_size() -> None:
    loaded = _load()

    assert loaded["columns"] == [["Number", "int"], ["Name", "str"], ["Size", "int"]]


def test_the_plugin_does_not_import_the_package() -> None:
    assert _load()["package-imported"] is False


# ---------------------------------------------------------------------------
# PGF-010: which array the table is read from
# ---------------------------------------------------------------------------

_TABLE_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, sys

    from volatility3.framework import exceptions

    spec = importlib.util.spec_from_file_location("paging_files_under_test", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Name:
        def __init__(self, text):
            self.text = text
        def get_string(self):
            return self.text

    class PagingFile:
        def __init__(self, number, name, size):
            self.PageFileNumber, self.PageFileName, self.Size = number, Name(name), size

    class Pointer:
        def __init__(self, target, readable=True):
            self.target, self.readable = target, readable
        def __bool__(self):
            return self.target is not None
        def dereference(self):
            if not self.readable:
                raise exceptions.InvalidAddressException("layer", 0, "unreadable")
            return self.target

    class Kernel:
        def __init__(self, partition=None, array=None):
            self.partition, self.array = partition, array
        def get_symbol(self, name):
            table = {"MiSystemPartition": self.partition, "MmPagingFile": self.array}
            if table.get(name) is None:
                raise exceptions.SymbolError(name, "kernel", "no such symbol")
            return type("Symbol", (), {"address": 0x1000})
        def get_type(self, name):
            return type("Type", (), {"size": 4})
        def object(self, name, offset, subtype=None):
            if name == "_MI_PARTITION":
                return type("Partition", (), {"Vp": type("Vp", (), {"PagingFile": self.partition})})
            return self.array[(offset - 0x1000) // 4]

    def pointers(*entries):
        return list(entries) + [Pointer(None)] * (16 - len(entries))

    modern = pointers(Pointer(PagingFile(0, "\\\\??\\\\C:\\\\pagefile.sys", 100)), Pointer(PagingFile(1, "\\\\??\\\\C:\\\\swapfile.sys", 50)))
    win7 = pointers(Pointer(PagingFile(0, "\\\\??\\\\C:\\\\pagefile.sys", 262144)))
    broken = pointers(Pointer(PagingFile(0, "\\\\??\\\\C:\\\\pagefile.sys", 100)), Pointer(PagingFile(1, "x", 1), readable=False))

    def read(kernel):
        try:
            return [list(row) for row in module._read_rows(kernel)]
        except RuntimeError as exc:
            return "RuntimeError"

    print(json.dumps({
        "partition-only": read(Kernel(partition=modern)),
        "array-only": read(Kernel(array=win7)),
        "both": read(Kernel(partition=modern, array=win7)),
        "neither": read(Kernel()),
        "unreadable-element": read(Kernel(array=broken)),
    }))
    """,
)


def test_the_table_is_read_from_the_array_whose_symbol_exists() -> None:
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _TABLE_SCRIPT, str(PLUGIN_DIR / "paging_files.py")],
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )

    assert json.loads(completed.stdout.splitlines()[-1]) == {
        "partition-only": [[0, "\\??\\C:\\pagefile.sys", 100], [1, "\\??\\C:\\swapfile.sys", 50]],
        "array-only": [[0, "\\??\\C:\\pagefile.sys", 262144]],
        "both": [[0, "\\??\\C:\\pagefile.sys", 100], [1, "\\??\\C:\\swapfile.sys", 50]],
        "neither": "RuntimeError",
        "unreadable-element": "RuntimeError",
    }
