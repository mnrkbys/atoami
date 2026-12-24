# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``pe_headers.PEHeaders`` plugin inside the pinned Volatility environment (docs/design/14-quality-and-ops.md PEH-001 to PEH-006).

The plugin runs in Volatility's own virtual environment, so these tests start that environment's Python, and are skipped when it
cannot be found (set ``ATOAMI_VOLATILITY_PYTHON`` or install it where ``setup-tools`` puts it). The decisions are the
plugin's pure functions, so a byte string stands in for a region; the row building is checked with a substitute layer and VAD. A
real memory image is PEH-011, by hand.
"""

from __future__ import annotations

import json
import os
import struct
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
    reason="the pinned Volatility environment is not installed (set ATOAMI_VOLATILITY_PYTHON to run the pe_headers plugin test)",
)

PAGE = 0x1000

#: Runs inside Volatility's Python. ``argv[1]`` is the plugin file, standard input a JSON scenario; it prints the result as JSON.
_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, sys

    spec = importlib.util.spec_from_file_location("pe_headers_under_test", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    scenario = json.loads(sys.stdin.read())
    region = bytes.fromhex(scenario["region"])
    holes = [tuple(hole) for hole in scenario["holes"]]


    def read_at(offset, length):
        if offset < 0 or offset + length > len(region):
            return None
        if any(offset < start + size and start < offset + length for start, size in holes):
            return None
        return region[offset:offset + length]


    class Vad:
        def __init__(self, entry):
            self.entry = entry
        def get_start(self):
            return self.entry["start"]
        def get_end(self):
            return self.entry["end"]
        def get_protection(self, *_args):
            return self.entry["protection"]
        def get_private_memory(self):
            if self.entry.get("private_raises"):
                raise module.exceptions.InvalidAddressException("layer", self.entry["start"], "the VAD's metadata is not in memory")
            return self.entry["private"]
        def get_file_name(self):
            return self.entry["file"] if self.entry["file"] is not None else module.renderers.NotApplicableValue()

    class Layer:
        def __init__(self, entry):
            self.entry = entry
        def mapping(self, offset, length, ignore_errors=False):
            for start, size in self.entry["present"]:
                yield (self.entry["start"] + start, size, 0, size, "base")
        def read(self, address, length, pad=False):
            offset = address - self.entry["start"]
            data = read_at(offset, length)
            if data is None:
                raise module.exceptions.InvalidAddressException("layer", address, "not present")
            return data

    mode = scenario["mode"]
    if mode == "find":
        readable = [tuple(stretch) for stretch in scenario["readable"]] or [(0, len(region))]
        found = [
            {
                "offset": offset,
                "machine": header.machine,
                "is_dll": header.is_dll,
                "is_dotnet": header.is_dotnet,
                "size_of_image": header.size_of_image,
                "file_layout_size": header.file_layout_size,
                "time_date_stamp": header.time_date_stamp,
                "layout": layout,
            }
            for offset, header, layout in module.find_headers(read_at, readable)
        ]
        print(json.dumps(found))
    elif mode == "count":
        regions = [module.region_of(Layer(entry), Vad(entry), None) for entry in scenario["vads"]]
        print(json.dumps(module.count_regions(regions)))
    elif mode in ("survey", "generate"):
        import collections
        import os
        import types

        reads = collections.Counter()

        class ProcessLayer:
            # A process's layer: its VADs' mappings and bytes, counting the reads made through it.

            def __init__(self, pid, vads):
                self.pid = pid
                self.vads = vads
            def mapping(self, offset, length, ignore_errors=False):
                entry = next(vad for vad in self.vads if vad["start"] == offset)
                for start, size in entry["present"]:
                    yield (entry["start"] + start, size, 0, size, "base")
            def read(self, address, length, pad=False):
                reads[self.pid] += 1
                entry = next(vad for vad in self.vads if vad["start"] <= address <= vad["end"])
                data = read_at(address - entry["start"], length)
                if data is None:
                    raise module.exceptions.InvalidAddressException("layer", address, "not present")
                return data

        class Process:
            def __init__(self, entry):
                self.UniqueProcessId = entry["pid"]
                self.ImageFileName = entry["name"]
                self.entry = entry
            def add_process_layer(self):
                if self.entry.get("no_layer"):
                    raise module.exceptions.InvalidAddressException("layer", 0, "no directory table base")
                return f"layer-{self.entry['pid']}"

        processes = [Process(entry) for entry in scenario["processes"]]
        module.utility.array_to_string = lambda value: value
        module.vadinfo.VadInfo.protect_values = staticmethod(lambda *_args: None)
        module.vadinfo.VadInfo.list_vads = staticmethod(lambda process: [Vad(vad) for vad in process.entry["vads"]])
        layer_table = {f"layer-{p.entry['pid']}": ProcessLayer(p.entry["pid"], p.entry["vads"]) for p in processes if not p.entry.get("no_layer")}
        owner = types.SimpleNamespace(
            context=types.SimpleNamespace(modules={"kernel": types.SimpleNamespace(layer_name="l", symbol_table_name="s")}, layers=layer_table),
            config={"kernel": "kernel", "pid": scenario["pid"], "coverage_file": scenario["coverage_file"]},
        )
        owner._write_coverage = lambda entries: module.PEHeaders._write_coverage(owner, entries)
        owner._survey = lambda found: module.PEHeaders._survey(owner, found)
        owner._rows_of = module.PEHeaders._rows_of
        if mode == "survey":
            surveyed = module.PEHeaders._survey(owner, processes)
            print(json.dumps({"surveyed": [[pid, name, len(regions)] for pid, name, _layer, regions in surveyed]}))
        else:
            generator = module.PEHeaders._generator(owner, processes)
            first = next(generator)
            at_the_first_row = {
                "first_pid": first[1][0],
                "file_written": os.path.exists(scenario["coverage_file"]),
                "coverage": json.load(open(scenario["coverage_file"], encoding="utf-8")),
                "reads": dict(reads),
            }
            rest = [] if scenario.get("stop_after_first") else [row[1][0] for row in generator]
            print(json.dumps({**at_the_first_row, "pids_of_all_rows": [first[1][0], *rest]}))
    else:
        entry = scenario["vad"]
        rows = list(module.PEHeaders._rows_of_region(7, "evil.exe", Layer(entry), Vad(entry), None))
        print(json.dumps([[str(value) for value in row[1]] for row in rows]))
    """,
)


def _run(scenario: dict[str, Any]) -> Any:  # noqa: ANN401 -- the scenario and its result are the test's own JSON
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _SCRIPT, str(PLUGIN_DIR / "pe_headers.py")],
        input=json.dumps(scenario),  # a region in hex is longer than a Windows command line may be
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.splitlines()[-1])


def build_pe(
    *,
    pe32_plus: bool = True,
    dll: bool = False,
    dotnet: bool = False,
    machine: int | None = None,
    sections: tuple[tuple[int, int, int], ...] = ((0x1000, 0x200, 0x400),),
    number_of_sections: int | None = None,
    size_of_image: int = 0x3000,
    time_date_stamp: int = 0x5F000000,
    e_lfanew: int = 0x80,
    magic: int | None = None,
    pe_signature: bytes = b"PE\0\0",
) -> bytes:
    """The headers of a PE as bytes: a DOS header, the NT headers and a section table of ``(VirtualAddress, SizeOfRawData, PointerToRawData)``."""
    optional_size = 0xF0 if pe32_plus else 0xE0
    optional = bytearray(optional_size)
    struct.pack_into("<H", optional, 0, magic if magic is not None else (0x20B if pe32_plus else 0x10B))
    struct.pack_into("<I", optional, 56, size_of_image)
    directories_at = 112 if pe32_plus else 96
    struct.pack_into("<I", optional, directories_at - 4, 16)
    if dotnet:
        struct.pack_into("<II", optional, directories_at + 14 * 8, 0x2008, 0x48)
    characteristics = 0x2022 if dll else 0x0022
    file_header = struct.pack(
        "<HHIIIHH",
        machine if machine is not None else (0x8664 if pe32_plus else 0x14C),
        len(sections) if number_of_sections is None else number_of_sections,
        time_date_stamp,
        0,
        0,
        optional_size,
        characteristics,
    )
    table = b"".join(
        struct.pack("<8sIIIIIIHHI", b".sec", 0x100, virtual_address, raw_size, raw_pointer, 0, 0, 0, 0, 0x60000020)
        for virtual_address, raw_size, raw_pointer in sections
    )
    dos = bytearray(e_lfanew)
    dos[:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, e_lfanew)
    return bytes(dos) + pe_signature + file_header + bytes(optional) + table


def region_with(header: bytes, *, size: int = 4 * PAGE, at: int = 0, filler: int = 0, fill_from: int | None = None) -> bytes:
    """A region of ``size`` bytes with ``header`` placed ``at`` an offset, and (optionally) non-zero bytes from ``fill_from``."""
    data = bytearray([0] * size)
    if fill_from is not None:
        data[fill_from : fill_from + 0x100] = bytes([filler or 0x90] * 0x100)
    data[at : at + len(header)] = header
    return bytes(data[:size])


def _find(region: bytes, *, holes: list[tuple[int, int]] | None = None, readable: list[tuple[int, int]] | None = None) -> list[dict[str, Any]]:
    return _run({"mode": "find", "region": region.hex(), "holes": holes or [], "readable": readable or []})


def test_only_a_complete_pe_header_is_a_header_and_a_cut_off_one_is_not() -> None:
    """PEH-001: PE32 and PE32+ are headers; MZ alone, a far e_lfanew, no PE signature, a wrong magic and a header cut by the region's end are not."""
    good_32 = region_with(build_pe(pe32_plus=False))
    good_64 = region_with(build_pe())
    assert [row["machine"] for row in _find(good_32)] == [0x14C]
    assert [row["machine"] for row in _find(good_64)] == [0x8664]

    assert _find(region_with(b"MZ")) == []
    assert _find(region_with(build_pe(e_lfanew=4096))) == []
    assert _find(region_with(build_pe(pe_signature=b"NE\0\0"))) == []
    assert _find(region_with(build_pe(magic=0x107))) == []
    # The region ends inside the optional header.
    assert _find(region_with(build_pe(), size=0x80 + 24 + 0x40)) == []
    # The region ends inside the DOS header.
    assert _find(region_with(b"MZ" + bytes(0x10), size=0x20)) == []


def test_a_header_is_found_wherever_it_lies_in_the_region() -> None:
    """PEH-002: at the start, in the middle off a page boundary, and two in one region, with the offset each time."""
    header = build_pe(sections=((0x1000, 0x200, 0x400),))
    region = bytearray(region_with(header, size=8 * PAGE))
    region[0x2345 : 0x2345 + len(header)] = header
    region[0x5000 : 0x5000 + len(header)] = build_pe(pe32_plus=False)

    assert [row["offset"] for row in _find(bytes(region))] == [0, 0x2345, 0x5000]


def test_layout_is_file_image_or_same_by_the_first_section_with_contents() -> None:
    """PEH-003: raw0 below va0 with data between them is the file's layout, zeros between them is the memory layout, equal is same."""
    # The file layout: the sections' bytes sit at the raw pointer, right after the headers.
    for raw0, va0 in ((0x200, 0x1000), (0x400, 0x2000)):
        header = build_pe(sections=((va0, 0x200, raw0),))
        assert [row["layout"] for row in _find(region_with(header, size=4 * PAGE, fill_from=raw0))] == ["file"]
    # The memory layout: zeros from the end of the headers to the first section's virtual address.
    header = build_pe(sections=((0x1000, 0x200, 0x400),))
    assert [row["layout"] for row in _find(region_with(header, size=4 * PAGE))] == ["image"]
    # Equal pointers: the two layouts cannot be told apart.
    assert [row["layout"] for row in _find(region_with(build_pe(sections=((0x1000, 0x200, 0x1000),))))] == ["same"]
    # A section without contents does not count: the first with SizeOfRawData and PointerToRawData is the origin.
    sections = ((0x1000, 0, 0x200), (0x2000, 0x200, 0), (0x3000, 0x200, 0x400))
    header = build_pe(sections=sections)
    assert [row["layout"] for row in _find(region_with(header, size=4 * PAGE, fill_from=0x400))] == ["file"]


def test_layout_is_unknown_when_it_cannot_be_decided_and_never_image() -> None:
    """PEH-003a: no sections, too many, a table cut by the region's end, no section with contents, raw0 above va0, an unreadable range."""
    unknown_headers = {
        "no sections": build_pe(sections=(), number_of_sections=0),
        "97 sections": build_pe(sections=((0x1000, 0x200, 0x400),), number_of_sections=97),
        "no section with contents": build_pe(sections=((0x1000, 0, 0x400), (0x2000, 0x200, 0))),
        "raw0 above va0": build_pe(sections=((0x400, 0x200, 0x1000),)),
    }
    for name, header in unknown_headers.items():
        rows = _find(region_with(header, fill_from=0x400))
        assert [row["layout"] for row in rows] == ["unknown"], name

    # The section table runs past the end of the region: the header is a row all the same, and its layout is unknown.
    header = build_pe(sections=((0x1000, 0x200, 0x400),) * 4)
    cut = 0x80 + 24 + 0xF0 + 40 * 2
    assert [row["layout"] for row in _find(region_with(header, size=cut))] == ["unknown"]

    # The range between raw0 and va0 is not in memory.
    header = build_pe(sections=((0x1000, 0x200, 0x400),))
    assert [row["layout"] for row in _find(region_with(header), holes=[(0x400, 0x100)], readable=[(0, 0x400), (0x500, 4 * PAGE - 0x500)])] == [
        "unknown"
    ]


def test_the_columns_come_from_the_headers() -> None:
    """PEH-004: DLL and EXE, .NET and native, 32 and 64 bit, with the image size and the time stamp."""
    cases = [
        build_pe(dll=True, dotnet=False, pe32_plus=True, size_of_image=0x5000, time_date_stamp=123),
        build_pe(dll=False, dotnet=True, pe32_plus=False, size_of_image=0x9000, time_date_stamp=456, machine=0x14C),
    ]
    rows = [_find(region_with(header))[0] for header in cases]

    assert [(row["is_dll"], row["is_dotnet"], row["machine"], row["size_of_image"], row["time_date_stamp"]) for row in rows] == [
        (True, False, 0x8664, 0x5000, 123),
        (False, True, 0x14C, 0x9000, 456),
    ]


def _vad(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401 -- the scenario's own data
    entry: dict[str, Any] = {
        "start": 0x7FF600000000,
        "end": 0x7FF600000000 + 4 * PAGE - 1,
        "protection": "PAGE_READWRITE",
        "private": 1,
        "file": None,
        "present": [[0, 4 * PAGE]],
    }
    entry.update(overrides)
    return entry


def test_a_region_with_a_file_and_a_private_region_both_give_rows() -> None:
    """PEH-005: the file's path is in the row for a mapped region and absent for a private one; neither is left out."""
    region = region_with(build_pe())
    mapped = _run(
        {
            "mode": "rows",
            "region": region.hex(),
            "holes": [],
            "vad": _vad(file="\\Windows\\System32\\kernel32.dll", private=0, protection="PAGE_EXECUTE_WRITECOPY"),
        }
    )
    private = _run({"mode": "rows", "region": region.hex(), "holes": [], "vad": _vad()})

    assert [(row[0], row[1], row[4], row[5], row[6]) for row in mapped] == [
        ("7", "evil.exe", "PAGE_EXECUTE_WRITECOPY", "0", "\\Windows\\System32\\kernel32.dll")
    ]
    assert [(row[4], row[5]) for row in private] == [("PAGE_READWRITE", "1")]
    # No file: Volatility's own marker of a value that does not apply (shown as a missing value, not as a path).
    assert private[0][6] != "\\Windows\\System32\\kernel32.dll"
    assert private[0][2:4] == [str(0x7FF600000000), str(0x7FF600000000 + 4 * PAGE - 1)]


def _count(vads: list[dict[str, Any]]) -> dict[str, Any]:
    return _run({"mode": "count", "region": "", "holes": [], "vads": vads})


def test_coverage_counts_pages_the_mapping_reports_and_the_unbacked_executable_regions() -> None:
    """PEH-012 (ADR-0212): regions, regions with no page in memory, pages present, and the unbacked executable regions."""
    reservation = _vad(protection="PAGE_NOACCESS", end=0x7FF600000000 + (1 << 41) - 1, present=[[0x1000, 0x2000]])
    counts = _count(
        [
            _vad(protection="PAGE_EXECUTE_READWRITE", present=[[0, 4 * PAGE]]),  # unbacked executable, whole region present
            _vad(protection="PAGE_EXECUTE_READ", present=[[PAGE, 2 * PAGE]]),  # unbacked executable, the first page missing
            _vad(protection="PAGE_EXECUTE_READWRITE", present=[], private=0),  # unbacked executable, nothing present (not private)
            _vad(protection="PAGE_EXECUTE_WRITECOPY", file="\\Windows\\System32\\a.dll", present=[]),  # executable with a file: not counted
            _vad(protection="PAGE_READWRITE", present=[[0, PAGE]]),  # unbacked but not executable: not counted
            reservation,  # a huge reservation: only its present pages are counted, and it is no denominator
        ]
    )

    assert counts == {
        "regions": 6,
        "regions_absent": 2,
        "pages_present": 4 + 2 + 0 + 0 + 1 + 2,
        "unbacked_executable": {"regions": 3, "first_page_absent": 2, "absent": 1},
    }


def test_a_file_name_that_does_not_apply_counts_as_unbacked_because_it_is_what_vadinfo_reports() -> None:
    """PEH-012: ``get_file_name()`` gives "not applicable" for no path and for unreadable file metadata alike; the counts follow that."""
    counts = _count([_vad(protection="PAGE_EXECUTE_READ", file=None, private=0, present=[])])

    assert counts["unbacked_executable"] == {"regions": 1, "first_page_absent": 1, "absent": 1}


def test_an_empty_file_name_is_no_file_name_for_the_unbacked_executable_regions() -> None:
    """PEH-012: IR03 has executable regions whose ``vadinfo`` file is an empty string; they are counted with the ones that have none."""
    counts = _count([_vad(protection="PAGE_EXECUTE_READ", file="", private=0, present=[[0, PAGE]])])

    assert counts["unbacked_executable"] == {"regions": 1, "first_page_absent": 0, "absent": 0}


def _process(pid: int, name: str, vads: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:  # noqa: ANN401 -- the scenario's own data
    return {"pid": pid, "name": name, "vads": vads, **extra}


def _survey(processes: list[dict[str, Any]], pids: list[int], tmp_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    target = tmp_path / "pe_coverage.json"
    result = _run({"mode": "survey", "region": "", "holes": [], "processes": processes, "pid": pids, "coverage_file": str(target)})
    return result, json.loads(target.read_text(encoding="utf-8"))


def test_the_coverage_has_an_entry_for_a_process_with_no_row_and_names_the_pids_it_did_not_find(tmp_path: Path) -> None:
    """PEH-013: a process that gives no rows is still an entry; a pid pslist does not have is in ``pids_not_found``; no_layer is ``mapped: false``."""
    processes = [
        _process(300, "quiet.exe", [_vad(protection="PAGE_EXECUTE_READWRITE", present=[])]),
        _process(200, "gone.exe", [], no_layer=True),
    ]

    _result, coverage = _survey(processes, [200, 300, 999], tmp_path)

    assert coverage["pids_not_found"] == [999]
    assert [(entry["pid"], entry["mapped"]) for entry in coverage["processes"]] == [(200, False), (300, True)]
    assert coverage["processes"][0].keys() == {"pid", "process_name", "mapped"}
    assert coverage["processes"][1]["unbacked_executable"] == {"regions": 1, "first_page_absent": 1, "absent": 1}


def test_a_pid_given_twice_is_one_entry_in_the_order_it_first_appeared(tmp_path: Path) -> None:
    """PEH-013: ``[a, b, a]`` is two entries, ``a`` then ``b``, whatever order ``pslist`` returns them in."""
    processes = [_process(20, "b.exe", [_vad()]), _process(10, "a.exe", [_vad()])]

    _result, coverage = _survey(processes, [10, 20, 10], tmp_path)

    assert [entry["pid"] for entry in coverage["processes"]] == [10, 20]


def test_the_coverage_is_written_before_any_row_is_produced(tmp_path: Path) -> None:
    """PEH-014: the survey (which writes the file) is finished before the first row is built, so a job cut at ``max_rows`` has it whole."""
    result, coverage = _survey([_process(1, "x.exe", [_vad(), _vad()])], [1], tmp_path)

    assert result["surveyed"] == [[1, "x.exe", 2]]
    assert coverage["processes"][0]["regions"] == 2


def test_the_survey_finishes_before_the_first_row_and_an_unmapped_vad_stops_nothing(tmp_path: Path) -> None:
    """PEH-014: at the first row the file is written with every process's counts, later processes included, and none of them has been read yet.

    The second process has a VAD with no page in memory whose metadata raises when asked (as an unmapped VAD's can); it counts as absent and the
    scan goes on to the headers elsewhere.
    """
    header = build_pe()
    first = _vad(start=0x1000_0000, end=0x1000_0000 + 4 * PAGE - 1, protection="PAGE_EXECUTE_READWRITE", present=[[0, 4 * PAGE]])
    unmapped = _vad(start=0x2000_0000, end=0x2000_0000 + 4 * PAGE - 1, protection="PAGE_EXECUTE_READWRITE", present=[], private_raises=True)
    later = _vad(start=0x3000_0000, end=0x3000_0000 + 4 * PAGE - 1, present=[[0, 4 * PAGE]])
    target = tmp_path / "pe_coverage.json"

    result = _run(
        {
            "mode": "generate",
            "region": region_with(header).hex(),
            "holes": [],
            "processes": [_process(1, "first.exe", [first]), _process(2, "later.exe", [unmapped, later])],
            "pid": [1, 2],
            "coverage_file": str(target),
        }
    )

    assert result["first_pid"] == 1
    assert result["file_written"] is True
    counts = {entry["pid"]: entry for entry in result["coverage"]["processes"]}
    assert counts[2]["mapped"] is True
    assert (counts[2]["regions"], counts[2]["regions_absent"], counts[2]["pages_present"]) == (2, 1, 4)
    assert counts[2]["unbacked_executable"] == {"regions": 1, "first_page_absent": 1, "absent": 1}
    assert result["reads"].get("2", 0) == 0
    assert result["pids_of_all_rows"] == [1, 2]


def test_a_mapped_vad_whose_metadata_raises_is_not_asked_until_a_row_needs_it(tmp_path: Path) -> None:
    """PEH-014: the survey reads no row-only metadata, so a later process with such a mapped VAD is counted and the first row is still produced."""
    header = build_pe()
    first = _vad(start=0x1000_0000, end=0x1000_0000 + 4 * PAGE - 1, present=[[0, 4 * PAGE]])
    later = _vad(start=0x3000_0000, end=0x3000_0000 + 4 * PAGE - 1, present=[[0, 4 * PAGE]], private_raises=True)

    result = _run(
        {
            "mode": "generate",
            "region": region_with(header).hex(),
            "holes": [],
            "processes": [_process(1, "first.exe", [first]), _process(2, "later.exe", [later])],
            "pid": [1, 2],
            "coverage_file": str(tmp_path / "pe_coverage.json"),
            "stop_after_first": True,
        }
    )

    assert result["first_pid"] == 1
    counts = {entry["pid"]: entry for entry in result["coverage"]["processes"]}
    assert (counts[2]["mapped"], counts[2]["regions"], counts[2]["pages_present"]) == (True, 1, 4)
    assert result["reads"].get("2", 0) == 0


def test_a_page_that_is_not_in_memory_does_not_stop_the_scan() -> None:
    """PEH-006: the header on a present page is a row although a page between and a page after are missing."""
    header = build_pe()
    region = bytearray(region_with(header, size=6 * PAGE))
    region[4 * PAGE : 4 * PAGE + len(header)] = header
    holes = [(PAGE, PAGE), (5 * PAGE, PAGE)]
    readable = [(0, PAGE), (2 * PAGE, 3 * PAGE)]

    assert [row["offset"] for row in _find(bytes(region), holes=holes, readable=readable)] == [0, 4 * PAGE]


_LOAD_SCRIPT = textwrap.dedent(
    """
    import json, sys

    from volatility3 import framework, plugins

    framework.require_interface_version(2, 0, 0)
    plugins.__path__ = framework.constants.PLUGINS_PATH + [sys.argv[1]]
    failures = framework.import_files(plugins, True)
    plugin = framework.list_plugins()["pe_headers.PEHeaders"]
    print(json.dumps({
        "requirements": {requirement.name: requirement.optional for requirement in plugin.get_requirements()},
        "types": {requirement.name: type(requirement).__name__ for requirement in plugin.get_requirements()},
        "failures": [str(failure) for failure in failures],
        "package-imported": any(name.startswith("atoami") for name in sys.modules),
    }))
    """,
)


def test_the_plugin_is_loaded_from_the_plugin_directory_and_scans_no_process_unless_asked() -> None:
    """The plugin needs no project package, and ``pid`` is a requirement that must be given (no scan of every process)."""
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _LOAD_SCRIPT, str(PLUGIN_DIR)], capture_output=True, text=True, check=True, timeout=300
    )
    loaded = json.loads(completed.stdout.splitlines()[-1])

    assert loaded["requirements"] == {"kernel": False, "pid": False, "pslist": False, "vadinfo": False, "coverage_file": True}
    # PEH-010 (ADR-0212): the worker's internal option exists as an optional string; the public argument table does not list it (PEH-014).
    assert loaded["types"]["coverage_file"] == "StringRequirement"
    assert not [failure for failure in loaded["failures"] if "pe_headers" in failure]
    assert loaded["package-imported"] is False


def test_file_layout_size_is_where_the_last_section_with_contents_ends() -> None:
    """PEH-004a: sections in or out of file order, an empty section last, no section with contents, a table that is cut off."""
    ordered = ((0x1000, 0x200, 0x400), (0x2000, 0x300, 0x600), (0x3000, 0x100, 0x900))
    unordered = ((0x1000, 0x100, 0xA00), (0x2000, 0x200, 0x400), (0x3000, 0x300, 0x600))
    empty_last = ((0x1000, 0x200, 0x400), (0x2000, 0x300, 0x600), (0x3000, 0, 0xA00), (0x4000, 0x200, 0))
    no_contents = ((0x1000, 0, 0x400), (0x2000, 0x200, 0))

    assert [_find(region_with(build_pe(sections=sections)))[0]["file_layout_size"] for sections in (ordered, unordered, empty_last, no_contents)] == [
        0x900 + 0x100,
        0xA00 + 0x100,
        0x600 + 0x300,
        None,
    ]
    # The table is cut off by the end of the region: the header is still a row, the value is absent.
    header = build_pe(sections=((0x1000, 0x200, 0x400),) * 4)
    cut = region_with(header, size=0x80 + 24 + 0xF0 + 2 * 40)
    assert [row["file_layout_size"] for row in _find(cut)] == [None]
