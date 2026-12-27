# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``memprocfs.vad_dump`` and ``memprocfs.pe_headers`` (docs/design/14-quality-and-ops.md 14.77 MRG-001 to MRG-007; ADR-0218).

The driver is run against a stand-in for MemProcFS (a ``Vmm`` answering ``process()``, ``maps.vad()``, ``maps.vad_ex()``, ``memory.read_scatter()`` and
``memory.read()``). The worker runs for real with the launch of the driver replaced by a script that prints what a test asks for and writes the files it names.
The checks against a real image (MRG-008) need the memory samples and are not run here.
"""

# ruff: noqa: S101

from __future__ import annotations

import argparse
import json
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.core.adhoc_jobs import job_dir
from atoami.mcp import adhoc_catalog, adhoc_derivation, adhoc_memory, adhoc_tools
from atoami.runners.memory import adhoc, memprocfs_regions
from atoami.runners.memory.adhoc import AdhocParamError
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from atoami.runners.memory.memprocfs import DRIVER_PATH
from atoami.runners.memory.memprocfs_driver import driver as memprocfs_driver
from atoami.runners.memory.volatility import PLUGIN_DIR
from tests.fake_tool import python_script_launcher
from tests.test_adhoc_worker import ARTIFACT_ID as WORKER_ARTIFACT_ID
from tests.test_adhoc_worker import HOST_ID as WORKER_HOST_ID
from tests.test_dump_worker import _accept, _case, _dumped, _dumps, _finish
from tests.test_mcp_adhoc_memory import ARTIFACT_ID, CASE_ID, HOST_ID, _failure, _memory_case, _spawn_with

PAGE = 4096
VAD_DUMP = memprocfs_regions.VAD_DUMP_TOOL
PE_HEADERS = memprocfs_regions.PE_HEADERS_TOOL


# --- MRG-001: the arguments -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "max_bytes", "field"),
    [
        pytest.param({"address": 1}, None, "pid", id="no-pid"),
        pytest.param({"pid": 4}, None, "address", id="no-address"),
        pytest.param({"pid": "4", "address": 1}, None, "pid", id="pid-not-an-integer"),
        pytest.param({"pid": 2**32, "address": 1}, None, "pid", id="pid-out-of-range"),
        pytest.param({"pid": 4, "address": 2**64}, None, "address", id="address-out-of-range"),
        pytest.param({"pid": 4, "address": 1, "base": 1}, None, "base", id="not-an-argument"),
        pytest.param({"pid": 4, "address": 1}, 0, "max_bytes", id="max-bytes-zero"),
        pytest.param({"pid": 4, "address": 1}, 1 << 40, "max_bytes", id="max-bytes-over-the-servers"),
    ],
)
def test_a_vad_dump_request_the_table_cannot_run_is_refused_naming_the_argument(args: dict[str, Any], max_bytes: object, field: str) -> None:
    with pytest.raises(AdhocParamError) as caught:
        memprocfs_regions.validate_vad_dump_args(VAD_DUMP, args, max_bytes=max_bytes, limit=1 << 30)

    assert caught.value.field == field


@pytest.mark.parametrize(
    ("args", "field"),
    [
        pytest.param({}, "pid", id="no-pid"),
        pytest.param({"pid": []}, "pid", id="empty"),
        pytest.param({"pid": list(range(17))}, "pid", id="seventeen"),
        pytest.param({"pid": [4], "address": 1}, "address", id="not-an-argument"),
    ],
)
def test_a_pe_headers_request_the_table_cannot_run_is_refused_naming_the_argument(args: dict[str, Any], field: str) -> None:
    with pytest.raises(AdhocParamError) as caught:
        memprocfs_regions.validate_pe_headers_args(PE_HEADERS, args)

    assert caught.value.field == field


def test_the_arguments_are_those_of_the_volatility_tools_they_stand_beside() -> None:
    memprocfs_regions.validate_vad_dump_args(VAD_DUMP, {"pid": 2**32 - 1, "address": 2**64 - 1}, max_bytes=1, limit=1)
    memprocfs_regions.validate_pe_headers_args(PE_HEADERS, {"pid": list(range(16))})

    assert memprocfs_regions.VAD_DUMP_ARGS is adhoc.DUMP_PLUGINS["windows.vadinfo.VadInfo"]
    assert memprocfs_regions.PE_HEADERS_ARGS is adhoc.PLUGINS["pe_headers.PEHeaders"]


# --- MRG-002: the catalog and the acceptance ---------------------------------------------------------------------------


def test_the_catalog_declares_both_tools_without_the_volatility_warm_up() -> None:
    analysis = adhoc_catalog.declaration(adhoc_catalog.ANALYSIS, PE_HEADERS)
    derivation = adhoc_catalog.declaration(adhoc_catalog.DERIVATION, VAD_DUMP)

    assert analysis is not None
    assert derivation is not None
    assert analysis.requires_warmup is False
    assert derivation.requires_warmup is False
    assert [name for name, _ in analysis.columns] == [name for name, _ in memprocfs_regions.PE_HEADERS_COLUMNS]
    assert [name for name, _ in derivation.columns] == [name for name, _ in memprocfs_regions.VAD_DUMP_COLUMNS]
    assert (analysis.external_tool, derivation.external_tool) == ("memprocfs", "memprocfs")


def _context(tmp_path: Path) -> Any:  # noqa: ANN401
    """A windows case whose memory_dir has no Volatility warm-up and whose ``tools.memprocfs`` names a file."""
    context, _case_dir = _memory_case(tmp_path, warmup=False)
    stand_in = tmp_path / "stub-tools" / "memprocfs"
    stand_in.write_text("", encoding="utf-8")
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    tools["tools"]["memprocfs"] = str(stand_in)
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    return context


def _base(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": tool, "args": args}


def test_both_are_accepted_before_any_analysis_and_refused_when_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(tmp_path)
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        analysis = adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _base(PE_HEADERS, {"pid": [4]}))
        derivation = adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(
            context, {**_base(VAD_DUMP, {"pid": 4, "address": "0x1000"}), "max_bytes": 1 << 20}
        )
    assert analysis.operation_id != derivation.operation_id

    off = replace(context, mcp_config=context.mcp_config.model_copy(update={}, deep=True))
    off.mcp_config.mcp.adhoc.memory.enabled = False
    assert (
        _failure(lambda: adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(off, _base(PE_HEADERS, {"pid": [4]}))).error_object.error_code
        == "E_ADHOC_TOOL_UNAVAILABLE"
    )
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    del tools["tools"]["memprocfs"]
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    refused = _failure(lambda: adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, _base(VAD_DUMP, {"pid": 4, "address": 1})))
    assert refused.error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"


def test_list_adhoc_tools_names_both_and_neither_needs_an_analysis(tmp_path: Path) -> None:
    items = {item.tool: item for item in adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(_context(tmp_path), {}).items}

    assert items[PE_HEADERS].available is True
    assert items[PE_HEADERS].requires_analysis is False
    assert items[PE_HEADERS].kind == "analysis"
    assert items[VAD_DUMP].available is True
    assert items[VAD_DUMP].requires_analysis is False
    assert items[VAD_DUMP].kind == "derivation"
    assert "windows.vadinfo.VadInfo" in items
    assert "pe_headers.PEHeaders" in items


def test_a_bad_vad_dump_request_is_refused_as_a_parameter_error(tmp_path: Path) -> None:
    context = _context(tmp_path)

    failure = _failure(lambda: adhoc_derivation.START_ADHOC_DERIVATION_TOOL.handler(context, _base(VAD_DUMP, {"pid": 4})))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "address"


@pytest.mark.parametrize(("pid", "example"), [([1234], "give 1234, not [1234]"), ([1, 2], None), ([-1], None), ([], None), (["4"], None)])
@pytest.mark.parametrize("tool", [VAD_DUMP, "windows.vadinfo.VadInfo"])
def test_a_pid_given_as_an_array_is_told_to_be_one_integer(tool: str, pid: list[Any], example: str | None) -> None:
    """TDN-007."""
    validate = memprocfs_regions.validate_vad_dump_args if tool == VAD_DUMP else adhoc.validate_dump_args
    with pytest.raises(AdhocParamError) as caught:
        validate(tool, {"pid": pid, "address": 0})

    assert caught.value.field == "pid"
    assert "one integer, not an array" in caught.value.reason
    if example is None:
        assert "give" not in caught.value.reason
    else:
        assert example in caught.value.reason


# --- the stand-in for MemProcFS ---------------------------------------------------------------------------------------


class _Memory:
    """``memory.read_scatter()`` and ``memory.read()`` over pages that are bytes or ``None`` (not readable), by page address."""

    def __init__(self, pages: dict[int, bytes | None]) -> None:
        self.pages = pages
        self.scatter_calls: list[int] = []
        self.raise_on_scatter = False

    def read_scatter(self, addresses: list[int], _flags: int = 0) -> list[dict[str, Any]]:
        self.scatter_calls.append(len(addresses))
        if self.raise_on_scatter or not any(self.pages.get(address) is not None for address in addresses):
            msg = "VirtualMemory.read_scatter(): Failed."
            raise RuntimeError(msg)
        return [
            {"addr": address, "va": address, "size": PAGE, "data": self.pages.get(address) or bytes(PAGE), "f": self.pages.get(address) is not None}
            for address in addresses
        ]

    def read(self, address: int, length: int, _flags: int = 0) -> bytes:
        data = b""
        for page in range(address - address % PAGE, address + length, PAGE):
            content = self.pages.get(page)
            if content is None:
                return b""
            data += content
        return data[address % PAGE : address % PAGE + length]


class _Maps:
    def __init__(self, vads: list[dict[str, Any]], pages_of: dict[int, list[int]], *, broken: bool = False) -> None:
        self._vads = vads
        self._pages = [address for vad in vads for address in pages_of[vad["start"]]]
        self._broken = broken

    def vad(self) -> list[dict[str, Any]]:
        if self._broken:
            msg = "ProcessMaps.vad(): Failed."
            raise RuntimeError(msg)
        return self._vads

    def vad_ex(self, base: int, count: int) -> list[dict[str, Any]]:
        return [{"va": address} for address in self._pages[base : base + count]]


class _Process:
    def __init__(self, pid: int, name: str, regions: list[tuple[int, list[bytes | None], str, str]], *, broken: bool = False) -> None:
        """``regions``: ``(start, pages, protection, type)``; a page is bytes or ``None``."""
        self.pid, self.name = pid, name
        pages: dict[int, bytes | None] = {}
        vads: list[dict[str, Any]] = []
        pages_of: dict[int, list[int]] = {}
        base = 0
        for start, contents, protection, kind in regions:
            addresses = [start + index * PAGE for index in range(len(contents))]
            pages.update(dict(zip(addresses, contents, strict=True)))
            vads.append(
                {
                    "start": start,
                    "end": start + len(contents) * PAGE - 1,
                    "cvadex-pages": len(addresses),
                    "cvadex-pages-base": base,
                    "protection": protection,
                    "type": kind,
                }
            )
            pages_of[start] = addresses
            base += len(addresses)
        self.memory = _Memory(pages)
        self.maps = _Maps(vads, pages_of, broken=broken)


class _Vmm:
    def __init__(self, *processes: _Process) -> None:
        self._processes = {process.pid: process for process in processes}

    def process(self, pid: int) -> _Process:
        if pid not in self._processes:
            msg = f"Vmm.process(): No such process - {pid}."
            raise RuntimeError(msg)
        return self._processes[pid]


def _page(fill: int) -> bytes:
    return bytes([fill]) * PAGE


START = 0x7FF600000000


def _pe_page(*, machine: int = 0x8664) -> bytes:
    """A page holding a PE32+ header with no sections: ``MZ``, ``e_lfanew`` 0x80, ``PE\\0\\0``, a file header and an optional header of 0xF0 bytes."""
    page = bytearray(PAGE)
    page[0:2] = b"MZ"
    struct.pack_into("<I", page, 0x3C, 0x80)
    page[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", page, 0x84, machine, 0, 0x5EF6A2D6, 0, 0, 0xF0, 0x2022)
    struct.pack_into("<H", page, 0x98, 0x20B)
    struct.pack_into("<I", page, 0x98 + 56, 0x4000)
    return bytes(page)


# --- MRG-003: the driver's vad-dump --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("readable", "absent", "ranges", "omitted"),
    [
        pytest.param([True, True], 0, [], 0, id="none"),
        pytest.param([False, False, False], 3, [{"offset": 0, "pages": 3}], 0, id="all"),
        pytest.param([False, True, True, False], 2, [{"offset": 0, "pages": 1}, {"offset": 3 * PAGE, "pages": 1}], 0, id="first-and-last"),
        pytest.param([True, False, False, True, False], 3, [{"offset": PAGE, "pages": 2}, {"offset": 4 * PAGE, "pages": 1}], 0, id="merged"),
    ],
)
def test_the_runs_of_absent_pages_are_merged_and_counted(readable: list[bool], absent: int, ranges: list[dict[str, int]], omitted: int) -> None:
    assert memprocfs_driver.absent_runs(readable) == (absent, ranges, omitted)


def test_runs_beyond_sixty_four_are_counted_and_left_out_and_the_last_listed_run_is_not_extended() -> None:
    readable = [index % 2 == 1 for index in range(2 * 70)]  # 70 runs of one absent page

    absent, ranges, omitted = memprocfs_driver.absent_runs(readable)

    assert (absent, len(ranges), omitted) == (70, 64, 6)
    assert all(entry["pages"] == 1 for entry in ranges)


def _options(tmp_path: Path, **overrides: Any) -> argparse.Namespace:  # noqa: ANN401
    values = {"pid": 7, "address": START + 0x1234, "output_dir": str(tmp_path), "max_bytes": 1 << 20, **overrides}
    return argparse.Namespace(**values)


def _printed(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


def test_the_region_is_written_page_by_page_with_zeros_for_pages_that_could_not_be_read_and_the_pages_are_counted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = [_page(1), None, None, _page(0), _page(5)]  # page 3 is read as zeros: present, not absent
    vmm = _Vmm(_Process(7, "evil.exe", [(START, pages, "p-rwx-", "     ")]))

    assert memprocfs_driver.vad_dump(vmm, _options(tmp_path)) == 0

    name = f"pid.7.vad.0x{START:x}-0x{START + 5 * PAGE - 1:x}.dmp"
    assert (tmp_path / name).read_bytes() == _page(1) + bytes(PAGE) * 3 + _page(5)
    (line,) = _printed(capsys)
    assert line["row"] == {
        "pid": 7,
        "process_name": "evil.exe",
        "region_start": START,
        "region_end": START + 5 * PAGE - 1,
        "protection": "p-rwx-",
        "vad_type": "private",
        "file_output": name,
    }
    assert line["coverage"] == {
        "file": name,
        "start": START,
        "end": START + 5 * PAGE - 1,
        "pages": 5,
        "absent_pages": 2,
        "ranges": [{"offset": PAGE, "pages": 2}],
        "ranges_omitted": 0,
    }


def test_a_scatter_that_fails_is_read_again_page_by_page_so_that_a_readable_page_is_not_taken_as_absent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    process = _Process(7, "evil.exe", [(START, [None], "p-rwx-", "     "), (START + 0x10000, [_page(9), None], "--r---", "Image")])
    process.memory.raise_on_scatter = True

    assert memprocfs_driver.vad_dump(_Vmm(process), _options(tmp_path, address=START + 0x10000)) == 0

    (line,) = _printed(capsys)
    assert line["coverage"]["absent_pages"] == 1
    assert line["coverage"]["ranges"] == [{"offset": PAGE, "pages": 1}]
    assert line["row"]["vad_type"] == "Image"


def test_a_region_is_read_in_chunks_of_the_scatter_size(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pages = [_page(1)] * (memprocfs_driver.SCATTER_PAGES + 1)
    process = _Process(7, "evil.exe", [(START, pages, "p-rw---", "File ")])

    memprocfs_driver.vad_dump(_Vmm(process), _options(tmp_path, max_bytes=1 << 30))

    assert process.memory.scatter_calls == [memprocfs_driver.SCATTER_PAGES, 1]
    assert _printed(capsys)[0]["coverage"]["absent_pages"] == 0


def test_a_region_over_max_bytes_writes_nothing_and_says_how_large_it_is(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vmm = _Vmm(_Process(7, "evil.exe", [(START, [_page(1)] * 4, "p-rw---", "     ")]))

    memprocfs_driver.vad_dump(vmm, _options(tmp_path, max_bytes=3 * PAGE))

    assert _printed(capsys) == [{"too_large": 4 * PAGE}]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("case", ["unknown-pid", "no-region", "vads-cannot-be-walked"])
def test_nothing_is_written_or_printed_for_a_process_or_a_region_that_is_not_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    process = _Process(7, "evil.exe", [(START, [_page(1)], "p-rw---", "     ")], broken=case == "vads-cannot-be-walked")
    options = _options(tmp_path, pid=8 if case == "unknown-pid" else 7, address=START + 10 * PAGE if case == "no-region" else START)

    assert memprocfs_driver.vad_dump(_Vmm(process), options) == 0

    assert _printed(capsys) == []
    assert list(tmp_path.iterdir()) == []


# --- MRG-004: the driver's pe-headers ------------------------------------------------------------------------------------


def _pe_options(tmp_path: Path, *pids: int) -> argparse.Namespace:
    return argparse.Namespace(pid=list(pids), coverage_file=str(tmp_path / "coverage.json"))


def test_headers_are_found_in_the_pages_that_could_be_read_and_the_coverage_is_written_before_the_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = (START, [_pe_page(), _page(0), None, _page(0)], "p-rwx-", "     ")  # private RWX: first page present, one absent in the middle
    image = (START + 0x100000, [_pe_page(machine=0x14C), _page(1)], "---wxc", "Image")
    hidden = (
        START + 0x200000,
        [None, _pe_page()],
        "p-rwx-",
        "Pf   ",
    )  # a pagefile-backed region whose first page is not readable, with a header on its second
    nothing = (START + 0x300000, [None, None], "p-rwx-", "     ")
    vmm = _Vmm(_Process(7, "evil.exe", [code, image, hidden, nothing]), _Process(9, "dead.exe", [], broken=True))

    assert memprocfs_driver.pe_headers(vmm, _pe_options(tmp_path, 7, 7, 9, 12)) == 0

    document = json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))
    assert document["pids_not_found"] == [12]
    seven, nine = document["processes"]
    assert nine == {"pid": 9, "process_name": "dead.exe", "mapped": False}
    assert seven == {
        "pid": 7,
        "process_name": "evil.exe",
        "mapped": True,
        "regions": 4,
        "regions_absent": 1,
        "pages_present": 3 + 2 + 1,
        "unbacked_executable": {"regions": 3, "first_page_absent": 2, "absent": 1},
    }
    rows = [line["row"] for line in _printed(capsys)]
    assert [(row["region_start"], row["header_offset"], row["vad_type"], row["machine"]) for row in rows] == [
        (START, 0, "private", 0x8664),
        (START + 0x100000, 0, "Image", 0x14C),
        (START + 0x200000, PAGE, "Pf", 0x8664),
    ], "a header is found wherever in a readable stretch it lies, not only at the start of the region"
    assert rows[0]["layout"] == "unknown"
    assert rows[0]["time_date_stamp"] == "2020-06-27T01:37:26.000000Z"
    assert rows[0]["time_date_stamp_unix_ms"] == 1593221846000
    assert set(rows[0]) == {name for name, _ in memprocfs_regions.PE_HEADERS_COLUMNS}


def test_the_pe_decisions_are_one_file_that_the_plugin_and_the_driver_both_load_by_path() -> None:
    parse = memprocfs_driver.load_pe_parse()

    source = PLUGIN_DIR.parent / "tool_shared" / "pe_parse.py"
    assert Path(parse.__file__) == source.resolve()
    assert "volatility3" not in source.read_text(encoding="utf-8")
    assert "atoami" not in source.read_text(encoding="utf-8").replace("atoami` imports", "")
    assert parse.parse_header(lambda offset, length: _pe_page()[offset : offset + length] if offset + length <= PAGE else None, 0).machine == 0x8664


def test_the_subcommands_are_dispatched_and_open_memprocfs_with_the_arguments_after_the_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[list[str]] = []
    vmm = _Vmm(_Process(7, "evil.exe", [(START, [_page(1)], "p-rw---", "File ")]))
    monkeypatch.setattr(memprocfs_driver, "version", lambda _name: "5.19.8")
    vmm.close = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(memprocfs_driver, "open_vmm", lambda arguments: opened.append(arguments) or vmm)

    code = memprocfs_driver.main(
        [
            "vad-dump",
            "--pid",
            "7",
            "--address",
            str(START),
            "--output-dir",
            str(tmp_path),
            "--max-bytes",
            "9999999",
            "--",
            "-device",
            "x.raw",
            "-waitinitialize",
        ]
    )
    assert code == 0
    assert opened == [["-device", "x.raw", "-waitinitialize"]]
    assert _printed(capsys)[0]["row"]["pid"] == 7

    coverage = tmp_path / "c.json"
    assert memprocfs_driver.main(["pe-headers", "--pid", "7", "--coverage-file", str(coverage), "--", "-device", "x.raw"]) == 0
    assert json.loads(coverage.read_text(encoding="utf-8"))["processes"][0]["pid"] == 7


# --- MRG-005: the conversion of what the driver prints ----------------------------------------------------------------


def _row() -> dict[str, Any]:
    return {
        "pid": 7,
        "process_name": "evil.exe",
        "region_start": START,
        "region_end": START + 0xFFF,
        "protection": "p-rwx-",
        "vad_type": "private",
        "file_output": "pid.7.vad.0x1-0x2.dmp",
    }


def test_the_address_columns_are_16_hexadecimal_digits() -> None:
    outcome = memprocfs_regions.vad_dump_outcome([json.dumps({"row": _row(), "coverage": {"file": "x"}})])

    assert outcome.row is not None
    assert outcome.row["region_start"] == f"0x{START:016x}"
    assert outcome.row["pid"] == 7


def test_no_line_is_nothing_and_a_too_large_is_its_size() -> None:
    assert memprocfs_regions.vad_dump_outcome([]) == memprocfs_regions.VadDumpOutcome()
    assert memprocfs_regions.vad_dump_outcome(['{"too_large": 5}']).too_large == 5


@pytest.mark.parametrize(
    "lines",
    [
        ["not json"],
        ['{"row": 1, "coverage": {}}'],
        ['{"too_large": 0}'],
        ['{"too_large": 5, "row": {}}'],
        [json.dumps({"row": {**_row(), "extra": 1}, "coverage": {}})],
        [json.dumps({"row": _row(), "coverage": {}}), json.dumps({"row": _row(), "coverage": {}})],
    ],
    ids=["not-json", "row-not-an-object", "zero-size", "mixed", "extra-column", "two-lines"],
)
def test_a_vad_dump_output_of_another_shape_is_a_schema_mismatch(lines: list[str]) -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        memprocfs_regions.vad_dump_outcome(lines)


@pytest.mark.parametrize(
    "line", ["nope", '{"x": 1}', '{"row": {"pid": 1}}', '{"row": 1}'], ids=["not-json", "no-row", "few-columns", "not-an-object"]
)
def test_a_pe_headers_line_of_another_shape_is_a_schema_mismatch(line: str) -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        list(memprocfs_regions.pe_header_rows([line]))


# --- the worker, with the driver replaced by a script ------------------------------------------------------------------

_STAND_IN = """
import json, sys
from pathlib import Path

here = Path(__file__).parent
if sys.argv[-1] == "--version":
    print("5.19.4")
    raise SystemExit(0)
plan = json.loads((here / "plan.json").read_text(encoding="utf-8"))
with (here / "launches.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if plan.get("exit_code"):
    sys.stderr.write(plan.get("stderr", ""))
    raise SystemExit(plan["exit_code"])
argv = sys.argv
if argv[3] == "vad-dump":
    out = Path(argv[argv.index("--output-dir") + 1])
    for name, size in plan.get("files", {}).items():
        (out / name).write_bytes(b"\\x01" * 4096 + b"\\0" * (size - 4096))
elif argv[3] == "pe-headers" and plan.get("coverage") is not None:
    Path(argv[argv.index("--coverage-file") + 1]).write_text(json.dumps(plan["coverage"]), encoding="utf-8")
for line in plan.get("lines", []):
    print(line, flush=True)
"""

END = START + 4 * PAGE - 1
NAME = f"pid.7.vad.{START:#x}-{END:#x}.dmp"
ADDRESS = START + 0x1234


def _launcher(tmp_path: Path, **plan: Any) -> Path:  # noqa: ANN401
    """The ``tools.yaml`` of a worker whose ``tools.memprocfs`` runs the stand-in with ``plan``."""
    stub = tmp_path / "stub"
    stub.mkdir(exist_ok=True)
    script = stub / "memprocfs_regions_stand_in.py"
    script.write_text(_STAND_IN, encoding="utf-8")
    (stub / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    tools = tmp_path / "tools.yaml"
    tools.write_text(yaml.safe_dump({"tools": {"memprocfs": str(python_script_launcher(script))}}), encoding="utf-8")
    return tools


def _run(case_dir: Path, tools: Path, operation_id: str = "op-1", **overrides: Any) -> Any:  # noqa: ANN401
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=tools,
        actor_username="tester",
        actor_origin="api",
        **{"timeout_seconds": 30.0, "max_rows": 1000, **overrides},
    )


def _launches(tmp_path: Path) -> list[list[str]]:
    return [json.loads(line) for line in (tmp_path / "stub" / "launches.jsonl").read_text(encoding="utf-8").splitlines()]


def _vad_line(*, name: str = NAME, absent: int = 2, ranges: list[dict[str, int]] | None = None, pages: int = 4) -> str:
    row = {**_row(), "region_start": START, "region_end": END, "file_output": name}
    coverage = {
        "file": name,
        "start": START,
        "end": END,
        "pages": pages,
        "absent_pages": absent,
        "ranges": [{"offset": 2 * PAGE, "pages": 2}] if ranges is None else ranges,
        "ranges_omitted": 0,
    }
    return json.dumps({"row": row, "coverage": coverage})


# --- MRG-006: the worker of memprocfs.vad_dump --------------------------------------------------------------------------


def test_a_region_is_written_by_the_driver_registered_and_its_absent_pages_come_from_the_same_pass(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, files={NAME: 4 * PAGE}, lines=[_vad_line()])
    _accept(case_dir, "op-1", tool=VAD_DUMP, args={"pid": 7, "address": ADDRESS}, max_bytes=1 << 20)

    result = _run(case_dir, tools)

    assert result.end is AdhocJobEnd.COMPLETED
    (command,) = _launches(tmp_path)
    assert command[:3] == ["-I", str(DRIVER_PATH), "vad-dump"]
    assert command[command.index("--pid") + 1] == "7"
    assert command[command.index("--address") + 1] == str(ADDRESS)
    assert command[command.index("--max-bytes") + 1] == str(1 << 20)
    memprocfs_arguments = command[command.index("--") + 1 :]
    assert memprocfs_arguments[-2:] == ["-disable-python", "-waitinitialize"]
    assert "-forensic" not in command
    assert _dumps(case_dir) == ["derived_files-001"]
    assert [path.name for path in (_dumped(case_dir) / "derived_files-001").iterdir()] == [NAME]
    manifest = json.loads((_dumped(case_dir) / "derived_files-001.json").read_text(encoding="utf-8"))
    assert manifest["tool"] == VAD_DUMP
    assert [row["file_output"] for row in manifest["rows"]] == [NAME]
    assert manifest["rows"][0]["region_start"] == f"0x{START:016x}"
    assert manifest["absent_pages"] == {NAME: {"pages": 2, "ranges": [{"offset": 2 * PAGE, "pages": 2}], "ranges_omitted": 0}}
    assert manifest["zero_pages"] == {NAME: 3}
    assert _finish(case_dir, "op-1")[0] == "success"
    assert not any((job_dir(case_dir, "op-1")).glob("vad_absent*")), "no second run and no sidecar"


def test_a_region_over_max_bytes_is_too_large_and_registers_nothing(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, lines=['{"too_large": 65536}'])
    _accept(case_dir, "op-1", tool=VAD_DUMP, args={"pid": 7, "address": ADDRESS}, max_bytes=4096)

    result = _run(case_dir, tools)

    assert result.error_code == "E_ADHOC_DUMP_TOO_LARGE"
    assert _dumps(case_dir) == []
    assert _finish(case_dir, "op-1")[1] == "E_ADHOC_DUMP_TOO_LARGE"


def test_a_file_larger_than_max_bytes_is_too_large_even_when_the_driver_did_not_say_so(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, files={NAME: 4 * PAGE}, lines=[_vad_line()])
    _accept(case_dir, "op-1", tool=VAD_DUMP, args={"pid": 7, "address": ADDRESS}, max_bytes=PAGE)

    assert _run(case_dir, tools).error_code == "E_ADHOC_DUMP_TOO_LARGE"
    assert _dumps(case_dir) == []


def test_an_address_in_no_region_writes_nothing_and_names_the_address(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path)
    _accept(case_dir, "op-1", tool=VAD_DUMP, args={"pid": 7, "address": ADDRESS}, max_bytes=1 << 20)

    result = _run(case_dir, tools)

    assert result.error_code == "E_ADHOC_DUMP_NOTHING_WRITTEN"
    assert _dumps(case_dir) == []
    assert _finish(case_dir, "op-1")[2]["dump_failures"]["targets"] == [{"requested": {"address": ADDRESS}}]
    assert not (job_dir(case_dir, "op-1") / "files").exists()


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(_vad_line(absent=5), id="absent-over-pages"),
        pytest.param(_vad_line(ranges=[{"offset": 3, "pages": 2}]), id="range-not-page-aligned"),
        pytest.param(_vad_line(pages=3), id="pages-not-the-files"),
        pytest.param(_vad_line(name="pid.7.vad.0x1-0x2.dmp"), id="bounds-not-the-names"),
    ],
)
def test_a_page_record_that_does_not_fit_the_file_is_a_schema_mismatch_and_leaves_nothing(tmp_path: Path, line: str) -> None:
    case_dir, _root = _case(tmp_path)
    name = json.loads(line)["row"]["file_output"]
    tools = _launcher(tmp_path, files={name: 4 * PAGE}, lines=[line])
    _accept(case_dir, "op-1", tool=VAD_DUMP, args={"pid": 7, "address": ADDRESS}, max_bytes=1 << 20)

    result = _run(case_dir, tools)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_OUTPUT_SCHEMA_MISMATCH")
    assert _dumps(case_dir) == []
    assert not (job_dir(case_dir, "op-1") / "files").exists()


def test_a_driver_that_fails_ends_the_dump_as_a_tool_failure_and_leaves_nothing(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, exit_code=2, stderr="boom")
    _accept(case_dir, "op-1", tool=VAD_DUMP, args={"pid": 7, "address": ADDRESS}, max_bytes=1 << 20)

    result = _run(case_dir, tools)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    assert _dumps(case_dir) == []
    assert not (job_dir(case_dir, "op-1") / "files").exists()


# --- MRG-007: the worker of memprocfs.pe_headers ------------------------------------------------------------------------


def _pe_line(offset: int = 0) -> str:
    row = {
        "pid": 7,
        "process_name": "evil.exe",
        "region_start": START,
        "region_end": END,
        "protection": "p-rwx-",
        "vad_type": "private",
        "header_address": START + offset,
        "header_offset": offset,
        "machine": 0x8664,
        "is_dll": True,
        "is_dotnet": False,
        "size_of_image": 0x4000,
        "file_layout_size": None,
        "time_date_stamp": "2020-06-27T01:37:26.000000Z",
        "time_date_stamp_unix_ms": 1593221846000,
        "layout": "unknown",
    }
    return json.dumps({"row": row})


def _coverage(pids: list[int]) -> dict[str, Any]:
    entry = {
        "pid": 7,
        "process_name": "evil.exe",
        "mapped": True,
        "regions": 4,
        "regions_absent": 1,
        "pages_present": 6,
        "unbacked_executable": {"regions": 1, "first_page_absent": 0, "absent": 0},
    }
    return {"processes": [entry], "pids_not_found": [pid for pid in pids if pid != 7]}


def _analysis(case_dir: Path) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    from atoami.core.adhoc_jobs import accept_lock, create_job  # noqa: PLC0415

    with accept_lock(case_dir):
        create_job(
            case_dir,
            operation_id="op-1",
            host_id=WORKER_HOST_ID,
            artifact_id=WORKER_ARTIFACT_ID,
            operation="adhoc_analysis",
            tool=PE_HEADERS,
            args={"pid": [7, 9]},
            basis=None,
            max_bytes=None,
            now=datetime.now(UTC),
        )


def test_the_rows_and_the_coverage_the_driver_wrote_are_kept(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, lines=[_pe_line(), _pe_line(0x1000)], coverage=_coverage([7, 9]))
    _analysis(case_dir)

    result = _run(case_dir, tools)

    assert result.end is AdhocJobEnd.COMPLETED
    (command,) = _launches(tmp_path)
    assert command[:3] == ["-I", str(DRIVER_PATH), "pe-headers"]
    assert [command[index + 1] for index, item in enumerate(command) if item == "--pid"] == ["7", "9"]
    rows = [json.loads(line) for line in (job_dir(case_dir, "op-1") / "result.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["header_offset"] for row in rows] == [0, 0x1000]
    assert rows[0]["header_address"] == f"0x{START:016x}"
    job = json.loads((job_dir(case_dir, "op-1") / "job.json").read_text(encoding="utf-8"))
    assert job["coverage"] == _coverage([7, 9])
    assert job["result_count"] == 2
    assert [column["name"] for column in job["columns"]] == [name for name, _ in memprocfs_regions.PE_HEADERS_COLUMNS]


def test_the_rows_are_cut_at_max_rows_and_the_job_is_marked_truncated(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, lines=[_pe_line(), _pe_line(0x1000), _pe_line(0x2000)], coverage=_coverage([7, 9]))
    _analysis(case_dir)

    assert _run(case_dir, tools, max_rows=2).end is AdhocJobEnd.COMPLETED

    job = json.loads((job_dir(case_dir, "op-1") / "job.json").read_text(encoding="utf-8"))
    assert (job["result_count"], job["truncated"]) == (2, True)


@pytest.mark.parametrize(
    "plan",
    [
        pytest.param({"lines": [_pe_line()]}, id="no-coverage-file"),
        pytest.param({"lines": [_pe_line()], "coverage": {"processes": []}}, id="coverage-of-another-shape"),
        pytest.param({"lines": [_pe_line()], "coverage": _coverage([7])}, id="a-pid-unaccounted-for"),
        pytest.param({"lines": ["not json"], "coverage": _coverage([7, 9])}, id="a-row-of-another-shape"),
    ],
)
def test_a_coverage_or_a_row_that_is_not_what_was_documented_is_a_schema_mismatch(tmp_path: Path, plan: dict[str, Any]) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, **plan)
    _analysis(case_dir)

    result = _run(case_dir, tools)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_OUTPUT_SCHEMA_MISMATCH")


def test_a_driver_that_fails_ends_the_analysis_as_a_tool_failure(tmp_path: Path) -> None:
    case_dir, _root = _case(tmp_path)
    tools = _launcher(tmp_path, exit_code=2, stderr="boom")
    _analysis(case_dir)

    result = _run(case_dir, tools)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")


# --- the listing of a dumped region (06章「ダンプ由来」) ---------------------------------------------------------------------


def test_a_dumped_regions_origin_is_its_vad_columns_not_a_mapping_count() -> None:
    from atoami.mcp.evidence_dump import DumpInfo, DumpManifest  # noqa: PLC0415

    outcome = memprocfs_regions.vad_dump_outcome([json.dumps({"row": _row(), "coverage": {"file": "x"}})])
    assert outcome.row is not None
    info = DumpInfo(source_artifact_id="memory_dir-001", operation_id="op-1", tool=VAD_DUMP, args={"pid": 7, "address": START}, basis=[])
    manifest = DumpManifest(info=info, rows=[outcome.row])

    assert manifest.file_origin("pid.7.vad.0x1-0x2.dmp") == {
        "pid": 7,
        "process_name": "evil.exe",
        "region_start": f"0x{START:016x}",
        "region_end": f"0x{START + 0xFFF:016x}",
        "protection": "p-rwx-",
        "vad_type": "private",
    }
    assert manifest.file_origin("other.dmp") is None
