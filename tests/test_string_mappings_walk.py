# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``string_mappings`` finds owners by walking page tables, and that equals asking ``mapping()`` (docs/design/14-quality-and-ops.md BST-023 to BST-025, ADR-0202).

The synthetic page tables are loaded into a real ``WindowsIntel32e`` layer of the pinned Volatility environment, which these tests start as a
subprocess (as ``test_string_mappings_plugin`` does), so an upgrade of Volatility that changes ``_translate`` fails here instead of changing rows.
They are skipped, and say so, when that environment is not installed.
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

_CANDIDATES = (Path("tools/volatility3/venv/bin/python"), Path("tools/volatility3/venv/Scripts/python.exe"))


def _volatility_python() -> Path | None:
    configured = os.environ.get("ATOAMI_VOLATILITY_PYTHON")
    candidates = (Path(configured),) if configured else _CANDIDATES
    return next((path for path in candidates if path.is_file()), None)


pytestmark = pytest.mark.skipif(
    _volatility_python() is None,
    reason="the pinned Volatility environment is not installed (set ATOAMI_VOLATILITY_PYTHON to run the page-table walk tests)",
)

#: Runs inside Volatility's Python. ``argv[1]`` is the plugin file, ``argv[2]`` the scenario name; it prints a JSON report.
_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, struct, sys

    from volatility3.framework import contexts, exceptions, interfaces
    from volatility3.framework.layers import intel

    spec = importlib.util.spec_from_file_location("string_mappings_under_test", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scenario = sys.argv[2]

    PRESENT, TRANSITION, PROTOTYPE, PSE, PAT = 1, 1 << 11, 1 << 10, 1 << 7, 1 << 12
    MIB, GIB = 1 << 20, 1 << 30
    LIMIT = 8 * GIB + 0x800  # the last 4 KiB frame of the image is only half there


    class Sparse(interfaces.layers.DataLayerInterface):
        \"\"\"A physical layer made of the table pages the scenario writes; it counts the reads of each table page.\"\"\"

        def __init__(self, context, name, pages):
            super().__init__(context=context, config_path=name, name=name)
            self.pages, self.reads = pages, {}

        @property
        def maximum_address(self):
            return getattr(self, "limit_override", LIMIT) - 1

        @property
        def minimum_address(self):
            return 0

        def is_valid(self, offset, length=1):
            return 0 <= offset and offset + length - 1 < getattr(self, "limit_override", LIMIT)

        def read(self, offset, length, pad=False):
            if not self.is_valid(offset, length) or offset in UNREADABLE:
                raise exceptions.InvalidAddressException(self.name, offset, "unreadable")
            self.reads[offset] = self.reads.get(offset, 0) + 1
            data = self.pages.get(offset & ~0xFFF, bytes(4096))
            start = offset & 0xFFF
            return data[start:start + length]

        def write(self, offset, data):
            raise NotImplementedError

        @classmethod
        def get_requirements(cls):
            return []


    UNREADABLE = set()
    context = contexts.Context()
    pages = {}
    physical = Sparse(context, "phys", pages)
    context.add_layer(physical)
    next_table = [0x100000]


    def table(entries):
        address = next_table[0]
        next_table[0] += 0x1000
        data = bytearray(4096)
        for index, entry in entries.items():
            struct.pack_into("<Q", data, index * 8, entry)
        pages[address] = bytes(data)
        return address


    def layer_of(name, root):
        context.config[name + ".memory_layer"] = "phys"
        context.config[name + ".page_map_offset"] = root
        layer = intel.WindowsIntel32e(context, name, name)
        context.add_layer(layer)
        return layer


    def reference(layer, wanted):
        \"\"\"What the plugin found with mapping(): every page of every run that lies in the physical layer.\"\"\"
        found = module.owners_of_pages(module._runs(layer, "phys"), wanted)
        return {page: sorted(virtuals) for page, virtuals in found.items()}


    def walked(layer, wanted, walker=None):
        walker = walker or module._TableWalker(layer, physical, wanted)
        return {page: sorted(virtuals) for page, virtuals in walker.owners(layer.config["page_map_offset"]).items()}


    def hexed(found):
        return {hex(page): [(hex(v), size) for v, size in virtuals] for page, virtuals in sorted(found.items())}


    if scenario == "equivalence":
        FRAME = lambda a: a >> 12  # noqa: E731
        edge = 8 * GIB  # the first byte past the whole frames of the image
        # A page table with every kind of 4 KiB entry. Index: meaning.
        leaf = table({
            0: 0x5000_0000 | PRESENT,                      # a present page
            1: 0x5000_1000 | TRANSITION,                   # in transition and not a prototype
            2: 0x5000_2000 | TRANSITION | PROTOTYPE,       # a prototype: not valid
            3: 0x5000_3000,                                # not present, not transition: not valid
            4: (edge - 0x1000) | PRESENT,                  # the last whole frame of the image
            5: edge | PRESENT,                             # the frame only half in the image: the chunk is not valid
            6: (edge + 0x1000) | PRESENT,                  # a frame wholly outside the image
            7: (0x5000_4000 << 32) | PSE | (1 << 7) | 0,   # an entry that points into the page file: bit 7, a swap offset, not valid
            8: 0x5000_5000 | PRESENT | 0x867,              # flags in the low bits are not part of the frame
            9: (1 << 50) | 0x5000_6000 | TRANSITION,       # a custom flag above the 45-bit frame field (the width WindowsIntel32e uses, not 52)
        })
        flagged_leaf = table({0: 0x5000_7000 | PRESENT})
        same = table({i: 0x5800_0000 | PRESENT for i in range(512)})   # 512 identical entries: no table
        small_dir = table({
            0: leaf | PRESENT,
            1: (0x4000_0000) | PRESENT | PSE,                          # a 2 MiB page
            2: (0x4020_0000 + 0x3000) | PRESENT | PSE | PAT,           # unaligned base, PAT bit set
            3: (edge - MIB) | PRESENT | PSE,                           # a 2 MiB chunk only partly inside the image
            4: same | PRESENT,                                         # a table of identical entries
            5: (LIMIT + 0x1000_0000) | PRESENT,                        # a table page outside the image: unreadable
            6: (0x4060_0000) | TRANSITION | PSE,                       # a large page in transition
            7: (0x4080_0000) | TRANSITION | PROTOTYPE | PSE,           # a prototype: not valid
            8: flagged_leaf | PRESENT | (1 << 50),                     # a table pointer with the same flag: its base is masked to 45 bits too
        })
        pointer = table({
            0: small_dir | PRESENT,
            1: (0x8000_0000) | PRESENT | PSE,                          # a 1 GiB page
            2: (edge - GIB + 0x200000) | PRESENT | PSE,                # a 1 GiB chunk partly outside
            3: 0xA000_0000 | 0x1000_0000_0 << 12 | PSE,                # not present
        })
        shared = pointer                                               # one PDPT used by the kernel and by two processes
        # The PML4 of process A and B point at the same PDPT (the kernel half, shared) and process A also has its own.
        own = table({0: leaf | PRESENT})
        own_dir = table({0: own | PRESENT})
        own_pointer = table({0: own_dir | PRESENT})
        root_a = table({0: own_pointer | PRESENT, 256: shared | PRESENT})
        root_b = table({256: shared | PRESENT, 257: shared | PRESENT})
        kernel = table({256: shared | PRESENT})
        # A PML4 that maps itself (the self-referencing entry Windows uses), and a PML4 whose only entry is unreadable.
        self_root = next_table[0]
        table({0x1ED: self_root | PRESENT, 1: pointer | PRESENT})
        broken = table({0: (LIMIT + 0x2000) | PRESENT})
        UNREADABLE.add(LIMIT + 0x1000_0000)

        interesting = set()
        for base in (0x5000_0000, 0x5000_1000, 0x5000_2000, 0x5000_3000, 0x5000_4000, 0x5000_5000, 0x5000_6000, 0x5000_7000, 0x5800_0000):
            interesting.add(base >> 12)
        for address in (edge - 0x1000, edge, edge + 0x1000):
            interesting.add(address >> 12)
        for base, count in ((0x4000_0000, 520), (0x4020_0000 + 0x3000, 520), (edge - MIB, 520), (0x4060_0000, 4), (0x4080_0000, 4), (0x8000_0000, 4), (edge - GIB + 0x200000, 4)):
            interesting.update((base >> 12) + k for k in (0, 1, 2, 3, count - 1, 255, 256, 511, 512) if k < count)
        for address in (self_root, shared, pointer, small_dir, leaf, own, same):
            interesting.add(address >> 12)
        wanted = sorted(interesting)

        report = {}
        for name, root in (("a", root_a), ("b", root_b), ("kernel", kernel), ("self", self_root), ("broken", broken)):
            layer = layer_of("l" + name, root)
            report[name] = {"mapping": hexed(reference(layer, wanted)), "walk": hexed(walked(layer, wanted))}
        # The same walker over all five layers, sharing its tables, answers the same.
        layers = {name: layer_of("s" + name, root) for name, root in (("a", root_a), ("b", root_b), ("kernel", kernel), ("self", self_root))}
        walker = module._TableWalker(layers["a"], physical, wanted)
        report["shared_walker"] = {name: hexed(walked(layer, wanted, walker)) for name, layer in layers.items()}
        report["frames"] = {k: hex(v >> 12) for k, v in {"valid": 0x5000_0000, "transition": 0x5000_1000, "prototype": 0x5000_2000, "last": edge - 0x1000, "half": edge, "outside": edge + 0x1000}.items()}
        print(json.dumps(report))

    elif scenario == "legacy":
        # 32-bit layers: real WindowsIntelPAE and WindowsIntel layers over small tables, asked through the plugin's own _owners.
        from volatility3.plugins.windows import pslist

        def small(entries, size="<Q"):
            address = next_table[0]
            next_table[0] += 0x1000
            data = bytearray(4096)
            for index, entry in entries.items():
                struct.pack_into(size, data, index * struct.calcsize(size), entry)
            pages[address] = bytes(data)
            return address

        pae_pt = small({1: 0x9000 | PRESENT, 5: 0xA000 | PRESENT})
        pae_pd = small({0: pae_pt | PRESENT})
        pae_root = small({0: pae_pd | PRESENT})
        # Entries 3 and 4 are contiguous both virtually and physically, so mapping() joins them into one 8 KiB run; each is still a 4 KiB translation.
        plain_pt = small({2: 0x9000 | PRESENT, 3: 0xB000 | PRESENT, 4: 0xC000 | PRESENT}, "<I")
        # A 4 MiB page (PSE) of the non-PAE layer, at virtual 4 MiB.
        plain_root = small({0: plain_pt | PRESENT, 1: 0x0100_0000 | PRESENT | (1 << 7)}, "<I")

        def walker_must_not_be_used(*_args, **_kwargs):
            raise AssertionError("the page-table walker was used for a 32-bit layer")

        module._TableWalker = walker_must_not_be_used
        pslist.PsList.list_processes = staticmethod(lambda **_kwargs: [])
        report = {}
        for name, cls, root in (("pae", intel.WindowsIntelPAE, pae_root), ("plain", intel.WindowsIntel, plain_root)):
            context.config[name + ".memory_layer"] = "phys"
            context.config[name + ".page_map_offset"] = root
            layer = cls(context, name, name)
            context.add_layer(layer)

            class Under(module.StringMappings):
                config = {"kernel": "kernel", "pid": None}

            Under.context = type("Ctx", (), {"layers": {"phys": physical, name: layer}})()
            wanted = sorted({0x9000 >> 12, 0xA000 >> 12, 0xB000 >> 12, 0xC000 >> 12, 0x0100_3000 >> 12})
            found = module.StringMappings._owners(object.__new__(Under), layer, "phys", wanted)
            expected = module.owners_of_pages(module._runs(layer, "phys"), wanted)
            report[name] = {
                "owners": {hex(page): [[owner, pid, name_, hex(virtual), size] for owner, pid, name_, virtual, size in places] for page, places in sorted(found.items())},
                "mapping": {hex(page): [[hex(v), size] for v, size in virtuals] for page, virtuals in sorted(expected.items())},
            }
        print(json.dumps(report))

    elif scenario == "swap":
        # A page-file entry in a layer that has a swap layer: Volatility maps the page into the swap layer, so mapping() yields a run whose
        # backing layer is the page file, and its offset is a number that is also a physical address the plugin may be asked about.
        swap = Sparse(context, "swap", {})
        swap.limit_override = 1 << 36
        context.add_layer(swap)
        SWAP_OFFSET = 0x5000_0000
        swapped = ((SWAP_OFFSET >> 12) << 32) | (1 << 7)        # not present, not transition, bit 7 set, a page-file offset above bit 32
        resident = 0x6000_0000 | PRESENT
        leaf = table({0: swapped, 1: resident, 2: (0x7000_0000 >> 12 << 32) | (1 << 7) | (3 << 1)})  # entry 2: a page file of another index
        directory = table({0: leaf | PRESENT})
        pointer = table({0: directory | PRESENT})
        root = table({0: pointer | PRESENT})
        context.config["w.memory_layer"] = "phys"
        context.config["w.page_map_offset"] = root
        context.config["w.swap_layers"] = True
        context.config["w.swap_layers.swap_layers0"] = "swap"
        layer = intel.WindowsIntel32e(context, "w", "w")
        context.add_layer(layer)
        # Frame 0 is asked for too: the swapped entry's frame field, read as an ordinary entry, is 0.
        wanted = sorted({0, SWAP_OFFSET >> 12, 0x6000_0000 >> 12, 0x7000_0000 >> 12})
        runs = list(layer.mapping(0, layer.maximum_address + 1, ignore_errors=True))
        print(json.dumps({
            "backing": sorted({run[4] for run in runs}),
            "swap_runs": [[hex(run[0]), hex(run[2])] for run in runs if run[4] == "swap"],
            "mapping": hexed(reference(layer, wanted)),
            "walk": hexed(walked(layer, wanted)),
        }))

    elif scenario == "shared_reads":
        leaf = table({0: 0x5000_0000 | PRESENT})      # the page table
        directory = table({0: leaf | PRESENT})        # the page directory
        pointer = table({0: directory | PRESENT})     # the PDPT, which the kernel half's PML4 entry points at
        no_frame = table({0: 0x7000_0000 | PRESENT})
        no_frame_dir = table({0: no_frame | PRESENT})
        no_frame_pointer = table({0: no_frame_dir | PRESENT})
        roots = [table({256: pointer | PRESENT, 1: no_frame_pointer | PRESENT}) for _ in range(5)]
        wanted = [0x5000_0000 >> 12]
        layers = [layer_of("p%d" % n, root) for n, root in enumerate(roots)]
        walker = module._TableWalker(layers[0], physical, wanted)
        owners = [walker.owners(layer.config["page_map_offset"]) for layer in layers]
        print(json.dumps({
            "owners": [hexed(found) for found in owners],
            "reads": {hex(address): count for address, count in physical.reads.items()},
            "shared": [hex(pointer), hex(directory), hex(leaf)],
            "roots": [hex(root) for root in roots],
            "no_frame": [hex(no_frame_pointer), hex(no_frame_dir), hex(no_frame)],
        }))
    """,
)


def _run(scenario: str) -> dict[str, Any]:
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _SCRIPT, str(PLUGIN_DIR / "string_mappings.py"), scenario], capture_output=True, text=True, check=False, timeout=300
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout.splitlines()[-1])


def test_the_walk_finds_the_owners_mapping_finds_in_every_kind_of_page_table() -> None:
    """BST-023: 4 KiB, 2 MiB and 1 GiB pages, partly or wholly outside frames, transition and prototype entries, identical tables, an unaligned PAT large
    page, a page-file entry, an unreadable table, a table shared by two processes and a self-referencing PML4 give what ``mapping()`` gives."""
    report = _run("equivalence")

    for name in ("a", "b", "kernel", "self", "broken"):
        assert report[name]["walk"] == report[name]["mapping"], name
    for name, found in report["shared_walker"].items():
        assert found == report[name]["mapping"], name  # one walker for every layer, sharing its tables
    frames = report["frames"]
    kernel = report["kernel"]["mapping"]
    # The scenario is not empty where it matters: what is valid is found, and what is not is not.
    assert frames["valid"] in report["a"]["mapping"]
    assert frames["transition"] in report["a"]["mapping"]
    assert frames["last"] in report["a"]["mapping"]
    assert "0x50006" in report["a"]["mapping"]  # the flag above bit 44 is not part of the frame
    assert "0x50007" in report["a"]["mapping"]  # nor is it part of a table pointer's base
    for absent in ("prototype", "half", "outside"):
        assert frames[absent] not in report["a"]["mapping"], absent
    assert report["broken"]["mapping"] == {}
    assert kernel  # the kernel half reaches the shared tables


def test_a_shared_table_is_read_once_per_level_however_many_processes_reach_it_and_a_table_without_a_wanted_page_gives_no_row() -> None:
    """BST-024: five processes share the kernel half; each of its table pages is read once, and the lowest table that holds no wanted frame yields nothing."""
    report = _run("shared_reads")
    reads = report["reads"]

    # Every process reaches the same kernel half, so all five answers are the same, not only the first with itself.
    assert all(found == report["owners"][0] for found in report["owners"])
    # The processes' own PML4 pages are read once each; a table the kernel half shares is read once, not once per process.
    for shared in report["shared"]:
        assert reads[shared] == 1, shared
    for root in report["roots"]:
        assert reads[root] == 1, root
    # Every process reaches the shared kernel half, so each owns the wanted page; the table that holds no wanted frame adds no row.
    wanted_found = [found for found in report["owners"] if found]
    assert len(wanted_found) == 5
    assert all(len(found) == 1 for found in wanted_found)
    assert all(len(next(iter(found.values()))) == 1 for found in wanted_found)
    # That table was read (it had to be looked at to know) once as well, and contributed nothing.
    for address in report["no_frame"]:
        assert reads[address] == 1, address


def test_a_32_bit_layer_is_asked_for_its_mapping_and_the_walker_is_not_used() -> None:
    """BST-025: ``WindowsIntel`` and ``WindowsIntelPAE`` keep the ``mapping()`` method (the walker raises if it is built for them)."""
    report = _run("legacy")

    for name in ("pae", "plain"):
        owners = {page: [[place[3], place[4]] for place in places] for page, places in report[name]["owners"].items()}
        assert owners == report[name]["mapping"], name
        assert owners, name  # the layers do map the asked pages
        assert all(place[0] == "kernel" for places in report[name]["owners"].values() for place in places)
    # The size is the translation's page size, not the length of the run mapping() joins: the contiguous 4 KiB entries stay 4096 each, and the
    # non-PAE layer's 4 MiB page is 4194304.
    plain = report["plain"]["owners"]
    assert [place[4] for place in plain["0xb"]] == [4096]
    assert [place[4] for place in plain["0xc"]] == [4096]
    assert [place[4] for place in plain["0x1003"]] == [4 * 1024 * 1024]
    assert all(place[4] == 4096 for places in report["pae"]["owners"].values() for place in places)


def test_a_page_file_run_is_not_an_owner_even_when_its_offset_is_a_wanted_physical_page() -> None:
    """BST-023: Volatility really yields a run backed by the swap layer, and neither it nor the entry's masked frame (0) is taken for physical memory."""
    report = _run("swap")

    assert report["backing"] == ["phys", "swap"]  # the layer maps one page into the page file and one into memory
    assert report["swap_runs"] == [["0x0", "0x50000000"]]
    assert report["walk"] == report["mapping"]
    assert list(report["mapping"]) == ["0x60000"]  # only the resident page; not the page file's offset (0x50000), nor frame 0
