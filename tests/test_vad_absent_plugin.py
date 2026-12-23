# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``vad_absent.VadAbsent`` plugin inside the pinned Volatility environment (docs/design/14-quality-and-ops.md MDP-022 (a), ADR-0217).

The plugin runs in Volatility's own virtual environment, so these tests start that environment's Python, and are skipped when it cannot be
found (as ``test_pe_headers_plugin`` is). The counting is the plugin's pure functions, checked with numbers standing in for a layer; the
entries and the sidecar are checked with a substitute process, layer and VAD. A real memory image is MDP-022 (h), by hand.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.memory.volatility import PLUGIN_DIR

if TYPE_CHECKING:
    from collections.abc import Sequence

_CANDIDATES = (Path("tools/volatility3/venv/bin/python"), Path("tools/volatility3/venv/Scripts/python.exe"))


def _volatility_python() -> Path | None:
    configured = os.environ.get("ATOAMI_VOLATILITY_PYTHON")
    candidates = (Path(configured),) if configured else _CANDIDATES
    return next((path for path in candidates if path.is_file()), None)


pytestmark = pytest.mark.skipif(
    _volatility_python() is None,
    reason="the pinned Volatility environment is not installed (set ATOAMI_VOLATILITY_PYTHON to run the vad_absent plugin test)",
)

PAGE = 0x1000

_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, os, sys, types

    spec = importlib.util.spec_from_file_location("vad_absent_under_test", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    scenario = json.loads(sys.argv[2])
    if scenario["mode"] == "runs":
        runs = module.absent_runs(scenario["pages"], [tuple(s) for s in scenario["stretches"]])
        print(json.dumps(runs))
    elif scenario["mode"] == "summarise":
        print(json.dumps(module.summarise(scenario["file"], scenario["start"], scenario["end"], [tuple(s) for s in scenario["stretches"]])))
    else:
        class Vad:
            def __init__(self, entry):
                self.entry = entry
            def get_start(self):
                return self.entry["start"]
            def get_end(self):
                return self.entry["end"]
        class Layer:
            def __init__(self, entry):
                self.entry = entry
            def mapping(self, start, size, ignore_errors=False):
                for offset, length in self.entry["stretches"]:
                    yield (start + offset, length, 0, length, "lower")
        class Process:
            def __init__(self, entry):
                self.entry = entry
                self.UniqueProcessId = entry["pid"]
            def add_process_layer(self):
                return f"layer-{self.entry['pid']}"
        processes = [Process(entry) for entry in scenario["processes"]]
        by_vad = {id(p): [Vad(v) for v in p.entry["vads"]] for p in processes}
        layers = {f"layer-{p.entry['pid']}": Layer({"stretches": [s for v in p.entry["vads"] for s in v["stretches"]]}) for p in processes}
        def list_vads(process, filter_func=lambda _: False):
            return [v for v in by_vad[id(process)] if not filter_func(v)]
        module.vadinfo.VadInfo.list_vads = staticmethod(list_vads)
        owner = types.SimpleNamespace(
            context=types.SimpleNamespace(layers=layers),
            config={"address": scenario["address"], "coverage_file": scenario["coverage_file"]},
        )
        entries = list(module.VadAbsent._entries(owner, processes))
        module.VadAbsent._write(owner, entries)
        print(json.dumps({"entries": entries, "sidecar": json.load(open(scenario["coverage_file"], encoding="utf-8")), "left": os.listdir(os.path.dirname(scenario["coverage_file"]))}))
    """,
)


def _run(scenario: dict[str, Any]) -> Any:  # noqa: ANN401 -- the scenario and its result are the test's own JSON
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _SCRIPT, str(PLUGIN_DIR / "vad_absent.py"), json.dumps(scenario)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.splitlines()[-1])


def _runs(pages: int, stretches: Sequence[tuple[int, int]]) -> list[list[int]]:
    return _run({"mode": "runs", "pages": pages, "stretches": [list(s) for s in stretches]})


@pytest.mark.parametrize(
    ("pages", "stretches", "expected"),
    [
        (1, [], [[0, 1]]),  # the region of the incident: one page the mapping does not report
        (3, [(0, 3 * PAGE)], []),  # every page present
        (6, [(PAGE, 2 * PAGE), (4 * PAGE, PAGE)], [[0, 1], [3, 1], [5, 1]]),  # several runs, the first and last page absent
        (4, [(PAGE, PAGE), (2 * PAGE, PAGE)], [[0, 1], [3, 1]]),  # touching stretches are one present run
        (4, [(2 * PAGE, PAGE), (0, PAGE)], [[1, 1], [3, 1]]),  # in any order
        (3, [(100, 3 * PAGE)], [[0, 1]]),  # a stretch that starts inside a page does not make that page present
        (3, [(0, 3 * PAGE - 100)], [[2, 1]]),  # nor does one that ends inside a page
        (2, [(0, 10 * PAGE)], []),  # a stretch past the region's end is cut at the end
    ],
)
def test_the_absent_runs_are_the_pages_no_stretch_covers_whole(pages: int, stretches: list[tuple[int, int]], expected: list[list[int]]) -> None:
    assert _runs(pages, stretches) == expected


def test_a_region_that_is_not_a_whole_number_of_pages_counts_its_last_short_page() -> None:
    """The file's last page may be short, and ``zero_pages`` counts it, so the absent count does too."""
    entry = _run({"mode": "summarise", "file": "f", "start": 0x1000, "end": 0x1000 + PAGE + 99, "stretches": []})

    assert (entry["pages"], entry["absent_pages"], entry["ranges"]) == (2, 2, [{"offset": 0, "pages": 2}])


def test_a_short_last_page_that_is_mapped_for_all_its_bytes_is_present() -> None:
    """The counterpart of the absent short tail: the page's span is the 100 bytes of the region, not 4096."""
    entry = _run({"mode": "summarise", "file": "f", "start": 0x1000, "end": 0x1000 + PAGE + 99, "stretches": [[0, PAGE + 100]]})
    short_only = _run({"mode": "summarise", "file": "f", "start": 0, "end": 99, "stretches": [[0, 100]]})
    cut = _run({"mode": "summarise", "file": "f", "start": 0, "end": 99, "stretches": [[0, 99]]})

    assert (entry["pages"], entry["absent_pages"], entry["ranges"]) == (2, 0, [])
    assert (short_only["pages"], short_only["absent_pages"]) == (1, 0)
    assert (cut["pages"], cut["absent_pages"]) == (1, 1)  # one byte short of the page's span is not present


def test_more_runs_than_the_cap_are_counted_but_not_listed() -> None:
    pages = 200
    stretches = [(page * PAGE, PAGE) for page in range(1, pages, 2)]  # every odd page present: 100 absent runs
    entry = _run({"mode": "summarise", "file": "f", "start": 0, "end": pages * PAGE - 1, "stretches": stretches})

    assert entry["absent_pages"] == 100
    assert len(entry["ranges"]) == 64
    assert entry["ranges_omitted"] == 36
    assert entry["ranges"][0] == {"offset": 0, "pages": 1}
    assert entry["ranges"][1] == {"offset": 2 * PAGE, "pages": 1}


def _scenario(tmp_path: Path, **overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the scenario's own data
    start = 0x7FF600000000
    vad = {"start": start, "end": start + 4 * PAGE - 1, "stretches": [[PAGE, PAGE]]}
    return {
        "mode": "run",
        "address": start + 0x10,
        "coverage_file": str(tmp_path / "sidecar.json"),
        "processes": [{"pid": 7, "vads": [vad, {"start": start + 0x100000, "end": start + 0x100000 + PAGE - 1, "stretches": []}]}],
        **overrides,
    }


def test_the_sidecar_names_the_file_volatility_writes_for_the_region_holding_the_address(tmp_path: Path) -> None:
    result = _run(_scenario(tmp_path))

    start = 0x7FF600000000
    (entry,) = result["entries"]
    assert entry["file"] == f"pid.7.vad.{start:#x}-{start + 4 * PAGE - 1:#x}.dmp"
    assert (entry["pages"], entry["absent_pages"]) == (4, 3)
    assert entry["ranges"] == [{"offset": 0, "pages": 1}, {"offset": 2 * PAGE, "pages": 2}]
    assert result["sidecar"] == {"files": result["entries"]}
    assert result["left"] == ["sidecar.json"]  # written through a temporary file that is gone


def test_an_address_in_no_region_leaves_an_empty_list(tmp_path: Path) -> None:
    result = _run(_scenario(tmp_path, address=1))

    assert result["sidecar"] == {"files": []}
