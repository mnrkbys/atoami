# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``string_mappings.StringMappings`` plugin inside the pinned Volatility environment (docs/design/14-quality-and-ops.md BST-015, BST-016).

The plugin runs in Volatility's own virtual environment, so these tests start that environment's Python. They are skipped, and
say so, when it cannot be found: set ``ATOAMI_VOLATILITY_PYTHON`` to its interpreter, or install it where
``setup-tools`` puts it (``tools/volatility3/venv``). The layers are substitutes that answer ``mapping()`` from a table, so the
conversion and the reverse map are checked without a memory image; a real image is BST-021, by hand.
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest

from atoami.runners.memory.volatility import PLUGIN_DIR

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
    reason="the pinned Volatility environment is not installed (set ATOAMI_VOLATILITY_PYTHON to run the string_mappings plugin test)",
)

#: Runs inside Volatility's Python. ``argv[1]`` is the plugin file, ``argv[2]`` a JSON scenario; it prints the rows as JSON.
_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, sys, tempfile
    from pathlib import Path, PurePosixPath

    from volatility3.framework import interfaces, renderers
    from volatility3.framework.layers import linear
    from volatility3.plugins.windows import pslist

    spec = importlib.util.spec_from_file_location("string_mappings_under_test", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scenario = json.loads(sys.argv[2])


    class Layer(linear.LinearlyMappedLayer):
        \"\"\"A layer that answers ``mapping()`` from a table of (offset, length, mapped_offset, mapped_length).\"\"\"

        def __init__(self, table, maximum, dependencies=(), location=None, config=None):
            self._table, self._maximum, self._dependencies, self.location, self._config = table, maximum, list(dependencies), location, config or {}

        @property
        def config(self):
            return self._config

        @property
        def maximum_address(self):
            return self._maximum

        @property
        def dependencies(self):
            return self._dependencies

        def mapping(self, offset, length, ignore_errors=False):
            for row in self._table:
                yield row if len(row) == 5 else (*row, "base")

    Layer.__abstractmethods__ = frozenset()


    class PlainLayer:
        \"\"\"A layer with no translation (a raw image's file layer).\"\"\"

        def __init__(self, location, maximum):
            self.location, self.maximum_address, self.dependencies, self.config = location, maximum, [], {}


    class Process:
        class _Name:
            class vol:
                count = 15
            def __init__(self, text):
                self.text = text
            def cast(self, *_args, **_kwargs):
                return self.text

        def __init__(self, pid, name, layer):
            self.UniqueProcessId, self.ImageFileName, self._layer = pid, self._Name(name), layer
        def add_process_layer(self):
            return self._layer


    layers = {"base": PlainLayer(PurePosixPath("/evidence", scenario["image"]).as_uri(), 1 << 40)}
    if scenario["physical"] is None:
        layers["phys"] = layers["base"]
    else:
        layers["phys"] = Layer(scenario["physical"], 1 << 40, dependencies=["base"], location=None)
    def table(runs):
        # The scenario gives (virtual, physical, size[, backing layer]); a layer answers (offset, length, mapped_offset, mapped_length, layer).
        return [(run[0], run[2], run[1], run[2], run[3] if len(run) > 3 else "phys") for run in runs]

    layers["kernel"] = Layer(table(scenario["kernel"]), 1 << 40, dependencies=["phys"], config={"memory_layer": "phys"})
    processes = []
    for entry in scenario["processes"]:
        layers["proc%d" % entry["pid"]] = Layer(table(entry["runs"]), 1 << 40)
        processes.append(Process(entry["pid"], entry["name"], "proc%d" % entry["pid"]))

    class Ctx:
        modules = {"kernel": type("Kernel", (), {"layer_name": "kernel"})()}
    Ctx.layers = layers
    Ctx = Ctx()


    def list_processes(context, kernel_module_name, filter_func=lambda _: False):
        return [process for process in processes if not filter_func(process)]

    pslist.PsList.list_processes = staticmethod(list_processes)

    strings = Path(tempfile.mkdtemp()) / "strings.jsonl"
    strings.write_text("".join(json.dumps(item) + "\\n" for item in scenario["strings"]), encoding="utf-8")

    class Under(module.StringMappings):
        context = Ctx
        config = {"kernel": "kernel", "pid": scenario.get("pid"), "strings_file": strings.as_uri()}

    rows = []
    for _depth, values in Under._generator(object.__new__(Under)):
        rows.append([
            None if isinstance(v, interfaces.renderers.BaseAbsentValue) else (int(v) if hasattr(v, "__int__") and not isinstance(v, str) else v)
            for v in values
        ])
    print(json.dumps(rows))
    """,
)


def _rows(**scenario: Any) -> list[list[Any]]:  # noqa: ANN401 -- the scenario is the test's own data
    python = _volatility_python()
    assert python is not None
    scenario.setdefault("image", "mem.vmem")
    scenario.setdefault("processes", [])
    scenario.setdefault("kernel", [])
    scenario.setdefault("physical", None)
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _SCRIPT, str(PLUGIN_DIR / "string_mappings.py"), json.dumps(scenario)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.splitlines()[-1])


GIB = 1 << 30


def test_a_raw_image_is_not_converted_and_a_position_in_a_page_file_has_no_address() -> None:
    """BST-015: the raw file offset is the physical address; the page file's offset is not an address at all."""
    rows = _rows(
        physical=None,
        image="mem.raw",
        kernel=[],
        strings=[{"file": "mem.raw", "file_offset": 0x5123}, {"file": "pagefile.sys", "file_offset": 0x5123}],
    )

    assert rows == [
        ["mem.raw", 0x5123, 0x5123, None, None, None, None, None],
        ["pagefile.sys", 0x5123, None, None, None, None, None, None],
    ]


def test_a_layer_whose_file_offsets_differ_from_the_physical_addresses_is_converted_by_its_table() -> None:
    """BST-015: the ``.vmsn`` case of ADR-0085 -- physical 4-9 GiB sits at file 3-8 GiB -- and an offset in no segment."""
    physical = [(0, 3 * GIB, 0, 3 * GIB), (4 * GIB, 5 * GIB, 3 * GIB, 5 * GIB)]
    # The kernel maps physical 0x22407d000 at the virtual page the ADR measured, in a process and in nothing else.
    process_runs = [(0x1C8F8872000, 0x22407D000, 0x1000)]
    rows = _rows(
        physical=physical,
        processes=[{"pid": 848, "name": "svchost.exe", "runs": process_runs}],
        strings=[
            {"file": "mem.vmem", "file_offset": 0x1E407D4DA},
            {"file": "mem.vmem", "file_offset": 1024},
            {"file": "mem.vmem", "file_offset": 9 * GIB},
        ],
    )

    assert rows[0] == ["mem.vmem", 0x1E407D4DA, 0x22407D4DA, "process", 848, "svchost.exe", 0x1C8F88724DA, 0x1000]
    # Below 3 GiB the table is the identity, and nothing maps that page: one row, no owner.
    assert rows[1] == ["mem.vmem", 1024, 1024, None, None, None, None, None]
    # Past the last segment of the table: no physical address.
    assert rows[2] == ["mem.vmem", 9 * GIB, None, None, None, None, None, None]


def test_every_page_of_a_run_is_registered_not_only_its_first() -> None:
    """BST-016: the defect of ``windows.strings`` was registering the first page of each run."""
    run = (0x7000_0000, 0x10000, 0x5000)  # five pages
    rows = _rows(
        processes=[{"pid": 4, "name": "System", "runs": [run]}],
        image="mem.raw",
        strings=[{"file": "mem.raw", "file_offset": 0x10000 + 0x3000 + 0x42}],
    )

    assert rows == [["mem.raw", 0x13042, 0x13042, "process", 4, "System", 0x7000_3042, 0x5000]]  # a layer without _mapping(): the run length


def test_a_page_mapped_by_the_kernel_and_two_processes_gives_one_row_for_each_and_pid_narrows_them() -> None:
    """BST-016: kernel first, then the processes by pid; ``pid`` keeps the kernel and that process only."""
    scenario = {
        "image": "mem.raw",
        "kernel": [(0xFFFF_8000_0000_0000, 0x20000, 0x1000)],
        "processes": [
            {"pid": 900, "name": "b.exe", "runs": [(0x4000_0000, 0x20000, 0x1000)]},
            {"pid": 800, "name": "a.exe", "runs": [(0x3000_0000, 0x20000, 0x1000), (0x3100_0000, 0x20000, 0x1000)]},
        ],
        "strings": [{"file": "mem.raw", "file_offset": 0x20010}],
    }

    everything = _rows(**scenario)
    narrowed = _rows(**scenario, pid=[900])

    assert [(row[3], row[4], row[6]) for row in everything] == [
        ("kernel", None, 0xFFFF_8000_0000_0010),
        ("process", 800, 0x3000_0010),
        ("process", 800, 0x3100_0010),
        ("process", 900, 0x4000_0010),
    ]
    assert [(row[3], row[4]) for row in narrowed] == [("kernel", None), ("process", 900)]


def test_a_page_mapped_nowhere_gives_one_row_without_an_owner_and_the_order_of_the_input_is_kept() -> None:
    rows = _rows(
        image="mem.raw",
        kernel=[(0x1000, 0x1000, 0x1000)],
        strings=[{"file": "mem.raw", "file_offset": 0x9000}, {"file": "mem.raw", "file_offset": 0x1008}, {"file": "mem.raw", "file_offset": 0x9004}],
    )

    assert [(row[1], row[3]) for row in rows] == [(0x9000, None), (0x1008, "kernel"), (0x9004, None)]


_LOAD_SCRIPT = textwrap.dedent(
    """
    import json, sys

    from volatility3 import framework, plugins

    framework.require_interface_version(2, 0, 0)
    plugins.__path__ = framework.constants.PLUGINS_PATH + [sys.argv[1]]
    failures = framework.import_files(plugins, True)
    plugin = framework.list_plugins()["string_mappings.StringMappings"]
    print(json.dumps({
        "requirements": sorted(requirement.name for requirement in plugin.get_requirements()),
        "failures": [str(failure) for failure in failures],
        "package-imported": any(name.startswith("atoami") for name in sys.modules),
    }))
    """,
)


def test_the_plugin_is_loaded_from_the_plugin_directory_with_the_requirements_the_worker_fills() -> None:
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _LOAD_SCRIPT, str(PLUGIN_DIR)], capture_output=True, text=True, check=True, timeout=300
    )
    loaded = json.loads(completed.stdout.splitlines()[-1])

    assert loaded["requirements"] == ["kernel", "pid", "pslist", "strings_file"]
    assert loaded["package-imported"] is False


@pytest.mark.parametrize("image", ["Memory Image.raw", "100% done.raw", "日本語 イメージ.vmem", "a+b#c?d.raw"])
def test_the_main_image_is_found_by_its_decoded_name_when_the_layer_holds_it_as_a_uri(image: str) -> None:
    """The command line's ``-f`` reaches the file layer percent-encoded; the documented image has spaces in its name."""
    rows = _rows(image=image, kernel=[(0x6000, 0x2000, 0x1000)], strings=[{"file": image, "file_offset": 0x2010}])

    assert rows == [[image, 0x2010, 0x2010, "kernel", None, None, 0x6010, 0x1000]]


def test_a_mapping_into_a_page_file_is_not_a_place_a_physical_page_is_mapped() -> None:
    """A swapped-out page's run holds an offset into the page file; the same number as a RAM address must not attribute the string to it."""
    rows = _rows(
        image="mem.raw",
        kernel=[(0x5000, 0x2000, 0x1000, "swap_layer1"), (0x9000, 0x3000, 0x1000)],
        processes=[
            {"pid": 123, "name": "swapped.exe", "runs": [(0x7000, 0x2000, 0x1000, "swap_layer1")]},
            {"pid": 456, "name": "resident.exe", "runs": [(0x8000, 0x2000, 0x1000)]},
        ],
        strings=[{"file": "mem.raw", "file_offset": 0x2010}, {"file": "mem.raw", "file_offset": 0x3010}],
    )

    assert [(row[1], row[3], row[4], row[6]) for row in rows] == [(0x2010, "process", 456, 0x8010), (0x3010, "kernel", None, 0x9010)]
