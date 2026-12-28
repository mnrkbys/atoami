# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``memprocfs.string_owner``: its arguments, the acceptance, the worker and the driver's layouts and owners (14章 MSO-001 to MSO-005;
docs/mcp/06-evidence-access.md「MemProcFSの文字列の持ち主」, ADR-0213).

The driver is run against a stand-in for MemProcFS (a ``Vmm`` that answers ``maps.memmap()``, ``maps.pfn()``, ``memory.read()`` and ``process()``) and
files written here: a crash dump, a ``.vmsn`` and flat images. The worker runs for real with the launch of the driver replaced by a script that prints
the rows a test asks for. The checks against real images (MSO-006 to MSO-008) are the ones that need the memory samples and are not run here.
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

from atoami.core.case import _sha256_for_path
from atoami.mcp import adhoc_memory, adhoc_tools
from atoami.runners.memory import adhoc_worker, memprocfs_owner
from atoami.runners.memory.adhoc import AdhocParamError, write_strings_file
from atoami.runners.memory.adhoc_worker import AdhocJobEnd, run_adhoc_job
from atoami.runners.memory.memprocfs import DRIVER_PATH
from atoami.runners.memory.memprocfs_driver import driver as memprocfs_driver
from tests.fake_tool import python_script_launcher
from tests.test_mcp_adhoc_memory import ARTIFACT_ID, CASE_ID, HOST_ID, _failure, _memory_case, _spawn_with
from tests.test_memprocfs_yara import _venv_with_python

PAGE = 4096
#: The name of the main image of the case ``_memory_case`` builds.
IMAGE = "memory.raw"


# --- MSO-001: the arguments -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "field"),
    [
        pytest.param({}, "strings", id="no-strings"),
        pytest.param({"strings": []}, "strings", id="empty"),
        pytest.param({"strings": [{"file": "mem.raw", "file_offset": 1}] * 10001}, "strings", id="10001"),
        pytest.param({"strings": [{"file": "mem.raw", "file_offset": 1, "string": "x"}]}, "strings", id="extra-key"),
        pytest.param({"strings": [{"file": "mem.raw", "file_offset": -1}]}, "strings", id="negative-offset"),
        pytest.param({"strings": [{"file": "mem.raw", "file_offset": 1}], "pid": [4]}, "pid", id="pid-is-not-an-argument"),
    ],
)
def test_a_request_the_table_cannot_run_is_refused_naming_the_argument(args: dict[str, Any], field: str) -> None:
    with pytest.raises(AdhocParamError) as caught:
        memprocfs_owner.validate_args(memprocfs_owner.TOOL, args)

    assert caught.value.field.startswith(field)  # an entry of strings is named strings[0]


def test_the_positions_are_the_ones_the_volatility_plugin_takes() -> None:
    memprocfs_owner.validate_args(memprocfs_owner.TOOL, {"strings": [{"file": "mem.raw", "file_offset": 2**63 - 1}]})

    assert memprocfs_owner.ARGS["strings"] is adhoc_memory.PLUGINS["string_mappings.StringMappings"]["strings"]


# --- the case, the stand-in launcher and the helpers --------------------------------------------------------------------

_STAND_IN = """
import json, os, signal, sys
from pathlib import Path

here = Path(__file__).parent
plan = json.loads((here / "plan.json").read_text(encoding="utf-8")) if (here / "plan.json").exists() else {}
if sys.argv[-1] == "--version":
    print("5.19.4")
    raise SystemExit(0)
with (here / "launches.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
    log.write(json.dumps({"strings": Path(sys.argv[sys.argv.index("--strings") + 1]).read_text(encoding="utf-8")}) + "\\n")
if plan.get("exit_code"):
    sys.stderr.write(plan.get("stderr", ""))
    raise SystemExit(plan["exit_code"])
for row in plan.get("rows", []):
    print(json.dumps(row), flush=True)
"""


def _case(tmp_path: Path, *, library: bool | None = None) -> tuple[Any, Path]:
    """A windows case whose memory_dir has no Volatility warm-up and whose ``tools.memprocfs`` is the stand-in (or a venv with or without the YARA library)."""
    context, case_dir = _memory_case(tmp_path, warmup=False)
    (tmp_path / "evidence" / ARTIFACT_ID / "pagefile.sys").write_bytes(b"\0" * PAGE)  # a page file the extraction scans, for the page file positions
    stand_in = tmp_path / "stub-tools" / "memprocfs_owner_stand_in.py"
    stand_in.write_text(_STAND_IN, encoding="utf-8")
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    tools["tools"]["memprocfs"] = str(python_script_launcher(stand_in) if library is None else _venv_with_python(tmp_path, library=library))
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(tmp_path / "evidence" / ARTIFACT_ID)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return context, case_dir


def _arguments(strings: list[dict[str, Any]] | None = None, **extra: object) -> dict[str, Any]:
    args = {"strings": strings if strings is not None else [{"file": IMAGE, "file_offset": 0x5123}], **extra}
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": memprocfs_owner.TOOL, "args": args}


def _start(context: Any, **kwargs: Any) -> Any:  # noqa: ANN401
    return adhoc_memory.START_MEMORY_PLUGIN_TOOL.handler(context, _arguments(**kwargs))


def _accept(context: Any, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> str:  # noqa: ANN401
    with monkeypatch.context() as patched:
        _spawn_with(patched, "idle")
        return _start(context, **kwargs).operation_id


def _row(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    row = {
        "file": IMAGE,
        "file_offset": 0x5123,
        "physical_address": 0x5123,
        "owner": "process",
        "pid": 2188,
        "process_name": "spoolsv.exe",
        "virtual_address": 0x1390123,
        "page_state": "Active",
        "page_kind": "ProcPriv",
        "verified": True,
    }
    return {**row, **overrides}


def _plan(context: Any, rows: list[dict[str, Any]], **plan: Any) -> None:  # noqa: ANN401
    (context.tools_config_path.parent / "stub-tools" / "plan.json").write_text(json.dumps({"rows": rows, **plan}), encoding="utf-8")


def _launches(context: Any) -> list[Any]:  # noqa: ANN401
    log = context.tools_config_path.parent / "stub-tools" / "launches.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _run(context: Any, case_dir: Path, operation_id: str) -> Any:  # noqa: ANN401
    return run_adhoc_job(
        case_dir,
        operation_id,
        tools_config_path=context.tools_config_path,
        actor_username="tester",
        actor_origin="api",
        timeout_seconds=30.0,
        max_rows=1000,
    )


def _stored(case_dir: Path, operation_id: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (case_dir / "adhoc" / operation_id / "result.jsonl").read_text(encoding="utf-8").splitlines()]


# --- MSO-002: the acceptance ------------------------------------------------------------------------------------------------


def test_a_request_is_accepted_before_any_analysis_and_its_files_are_checked_as_the_volatility_plugins_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, _ = _case(tmp_path)

    _accept(context, monkeypatch)

    for bad in ("elsewhere.bin", "../mem.raw", "/abs/mem.raw"):
        failure = _failure(lambda bad=bad: _start(context, strings=[{"file": bad, "file_offset": 1}]))
        assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID", bad


def test_the_yara_library_is_not_needed_but_the_switch_and_the_path_are(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _case(tmp_path, library=False)

    _accept(context, monkeypatch)  # a venv without the YARA library: memprocfs.yara would be unavailable, this tool is not

    off = replace(context, mcp_config=context.mcp_config.model_copy(update={}, deep=True))
    off.mcp_config.mcp.adhoc.memory.enabled = False
    assert _failure(lambda: _start(off)).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"
    tools = yaml.safe_load(context.tools_config_path.read_text(encoding="utf-8"))
    del tools["tools"]["memprocfs"]
    context.tools_config_path.write_text(yaml.safe_dump(tools), encoding="utf-8")
    assert _failure(lambda: _start(context)).error_object.error_code == "E_ADHOC_TOOL_UNAVAILABLE"


def test_list_adhoc_tools_names_the_tool_and_needs_no_analysis(tmp_path: Path) -> None:
    context, _ = _case(tmp_path, library=False)

    items = {item.tool: item for item in adhoc_tools.LIST_ADHOC_TOOLS_TOOL.handler(context, {}).items}

    assert items[memprocfs_owner.TOOL].available is True
    assert items[memprocfs_owner.TOOL].requires_analysis is False
    assert items["memprocfs.yara"].available is False  # the same venv, without the library


# --- MSO-004 / MSO-005: the worker ---------------------------------------------------------------------------------------


def test_the_driver_is_asked_for_the_positions_without_forensic_mode_and_one_row_per_position_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, case_dir = _case(tmp_path)
    strings = [{"file": IMAGE, "file_offset": 0x5123}, {"file": IMAGE, "file_offset": 0x9000}, {"file": "pagefile.sys", "file_offset": 0x1000}]
    operation_id = _accept(context, monkeypatch, strings=strings)
    _plan(
        context,
        [
            _row(),
            _row(
                file_offset=0x9000,
                physical_address=0x9000,
                owner="none",
                pid=None,
                process_name=None,
                virtual_address=None,
                page_state="Standby",
                page_kind="-",
                verified=None,
            ),
            _row(
                file="pagefile.sys",
                file_offset=0x1000,
                physical_address=None,
                owner="pagefile",
                pid=None,
                process_name=None,
                virtual_address=None,
                page_state=None,
                page_kind=None,
                verified=None,
            ),
        ],
    )

    result = _run(context, case_dir, operation_id)

    assert result.end is AdhocJobEnd.COMPLETED
    command, strings_given = _launches(context)
    assert command[:3] == ["-I", str(DRIVER_PATH), "owner"]
    assert command[command.index("--image-name") + 1] == IMAGE
    memprocfs_arguments = command[command.index("--") + 1 :]
    assert memprocfs_arguments[0] == "-device"
    assert memprocfs_arguments[-2:] == ["-disable-python", "-waitinitialize"]
    assert "-forensic" not in command
    assert "-license-accept-elastic-license-2-0" not in command
    assert [json.loads(line) for line in strings_given["strings"].splitlines()] == strings, "the positions travel in a file, as the plugin's do"
    rows = _stored(case_dir, operation_id)
    assert [row["owner"] for row in rows] == ["process", "none", "pagefile"]
    assert rows[0]["physical_address"] == "0x0000000000005123"
    assert rows[0]["virtual_address"] == "0x0000000001390123"
    assert rows[1]["physical_address"] == "0x0000000000009000"
    assert rows[1]["pid"] is None
    assert rows[1]["page_state"] == "Standby"
    assert rows[2]["physical_address"] is None
    assert rows[2]["virtual_address"] is None


def test_a_driver_that_fails_ends_the_job_as_a_tool_failure_and_one_that_prints_too_few_rows_is_a_schema_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, case_dir = _case(tmp_path)
    operation_id = _accept(context, monkeypatch)
    _plan(context, [], exit_code=2, stderr="boom")

    failed = _run(context, case_dir, operation_id)

    assert (failed.end, failed.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_EXEC_FAILED")
    second = _accept(context, monkeypatch, strings=[{"file": IMAGE, "file_offset": 1}, {"file": IMAGE, "file_offset": 2}])
    _plan(context, [_row()])

    short = _run(context, case_dir, second)

    assert (short.end, short.error_code) == (AdhocJobEnd.FAILED, "E_TOOL_OUTPUT_SCHEMA_MISMATCH")


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        json.dumps({"file": IMAGE}),
        json.dumps(_row(owner="shared")),
        json.dumps(_row(physical_address="0x5123")),
        json.dumps(_row(virtual_address=-1)),
        json.dumps(_row(physical_address=1 << 64)),
        json.dumps(_row(physical_address=True)),
    ],
    ids=["not-json", "missing-keys", "unknown-owner", "text-address", "negative-address", "address-over-64-bits", "boolean-address"],
)
def test_a_line_that_is_not_an_owner_row_is_a_schema_mismatch(line: str) -> None:
    with pytest.raises(ValueError, match="^E_TOOL_OUTPUT_SCHEMA_MISMATCH: "):
        list(memprocfs_owner.rows([line]))


def test_the_worker_and_the_catalog_know_the_tool() -> None:
    from atoami.mcp.adhoc_catalog import ANALYSIS, declaration  # noqa: PLC0415

    declared = declaration(ANALYSIS, memprocfs_owner.TOOL)

    assert declared is not None
    assert declared.requires_warmup is False
    assert [column["name"] for column in [{"name": name} for name, _ in memprocfs_owner.COLUMNS]] == [name for name, _ in declared.columns]
    assert adhoc_worker.memprocfs_owner is memprocfs_owner


# --- MSO-003: the layout of the image file -----------------------------------------------------------------------------------


def _crash_dump(path: Path, runs: list[tuple[int, int]], *, dump_type: int = 1, signature: bytes = b"PAGEDU64", total_extra: int = 0) -> list[bytes]:
    """A 64-bit crash dump: the header (0x2000 bytes) with its runs, then each run's pages (a distinct fill byte for each page); the pages written."""
    header = bytearray(0x2000)
    header[:8] = signature
    struct.pack_into("<I", header, 0x88, len(runs))
    for index, (base_page, page_count) in enumerate(runs):
        struct.pack_into("<QQ", header, 0x98 + 16 * index, base_page, page_count)
    struct.pack_into("<I", header, 0xF98, dump_type)
    pages: list[bytes] = []
    body = bytearray()
    for base_page, page_count in runs:
        for page in range(page_count):
            data = bytes([(base_page + page) % 250 + 1]) * PAGE
            pages.append(data)
            body += data
    path.write_bytes(bytes(header) + bytes(body) + b"\0" * total_extra)
    return pages


def test_a_full_crash_dump_is_laid_out_by_its_own_runs(tmp_path: Path) -> None:
    image = tmp_path / "mem.dmp"
    _crash_dump(image, [(1, 2), (0x100, 3)])

    segments = memprocfs_driver.crash_dump_segments(image)

    assert segments == [(0x2000, 2 * PAGE, 1 * PAGE), (0x2000 + 2 * PAGE, 3 * PAGE, 0x100 * PAGE)]
    assert memprocfs_driver.physical_address("crash_dump", segments, 0x2000 + 2 * PAGE + 5) == 0x100 * PAGE + 5
    assert memprocfs_driver.physical_address("crash_dump", segments, 0x100) is None, "the header holds no memory"


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(lambda p: _crash_dump(p, [(1, 2)], dump_type=5), id="bitmap-dump"),
        pytest.param(lambda p: _crash_dump(p, [(1, 2)], total_extra=PAGE), id="run-total-differs-from-the-file-size"),
        pytest.param(lambda p: _crash_dump(p, [(1, 2)], signature=b"PAGEDUMP"), id="32-bit-signature"),
        pytest.param(lambda p: p.write_bytes(b"PAGEDU64" + b"\0" * 100), id="short-header"),
    ],
)
def test_a_crash_dump_whose_layout_the_header_does_not_settle_has_no_segments(tmp_path: Path, build: Any) -> None:  # noqa: ANN401
    image = tmp_path / "mem.dmp"
    build(image)

    assert memprocfs_driver.crash_dump_segments(image) is None


def _vmware_meta(path: Path, regions: list[tuple[int, int, int]], *, magic: bytes = b"\xd2\xbe\xd2\xbe") -> None:
    """A ``.vmsn`` with a ``memory`` group of tags: ``regionsCount`` and, for each region, ``regionPPN``, ``regionPageNum`` and ``regionSize`` (in pages)."""

    def tag(name: str, indices: tuple[int, ...], value: int) -> bytes:
        flags = (len(indices) << 6) | 4
        return bytes([flags, len(name)]) + name.encode() + b"".join(struct.pack("<I", i) for i in indices) + struct.pack("<I", value)

    tags = tag("regionsCount", (), len(regions))
    for index, (ppn, page_number, size) in enumerate(regions):
        tags += tag("regionPPN", (index,), ppn) + tag("regionPageNum", (index,), page_number) + tag("regionSize", (index,), size)
    tags += b"\0\0"
    tag_location = struct.calcsize("<4sII") + struct.calcsize("<64sQQ")
    path.write_bytes(struct.pack("<4sII", magic, 0, 1) + struct.pack("<64sQQ", b"memory", tag_location, 0) + tags)


def test_a_vmem_is_laid_out_by_the_regions_of_its_vmss_or_else_its_vmsn(tmp_path: Path) -> None:
    image = tmp_path / "mem.vmem"
    image.write_bytes(b"\1" * (8 * PAGE))
    _vmware_meta(tmp_path / "mem.vmsn", [(0, 0, 3), (0x100, 3, 5)])
    assert memprocfs_owner.companion_file(image) == tmp_path / "mem.vmsn"

    assert memprocfs_driver.vmware_segments(image, memprocfs_owner.companion_file(image)) == [(0, 3 * PAGE, 0), (3 * PAGE, 5 * PAGE, 0x100 * PAGE)]
    _vmware_meta(tmp_path / "mem.vmss", [(0, 0, 8)])
    assert memprocfs_owner.companion_file(image) == tmp_path / "mem.vmss", "the .vmss is chosen first, as Volatility chooses it"
    assert memprocfs_driver.vmware_segments(image, memprocfs_owner.companion_file(image)) == [(0, 8 * PAGE, 0)]
    assert memprocfs_driver.vmware_segments(image, None) is None, "the driver reads no companion it was not given"


@pytest.mark.parametrize("case", ["no-companion", "wrong-magic", "no-regions", "cut-off"])
def test_a_vmem_without_usable_region_metadata_has_no_segments(tmp_path: Path, case: str) -> None:
    image = tmp_path / "mem.vmem"
    image.write_bytes(b"\1" * (4 * PAGE))
    if case == "wrong-magic":
        _vmware_meta(tmp_path / "mem.vmsn", [(0, 0, 4)], magic=b"XXXX")
    elif case == "no-regions":
        _vmware_meta(tmp_path / "mem.vmsn", [])
    elif case == "cut-off":
        _vmware_meta(tmp_path / "mem.vmsn", [(0, 0, 4)])
        meta = (tmp_path / "mem.vmsn").read_bytes()
        (tmp_path / "mem.vmsn").write_bytes(meta[: len(meta) - 20])

    assert memprocfs_driver.vmware_segments(image, memprocfs_owner.companion_file(image)) is None


class _Memory:
    def __init__(self, pages: dict[int, bytes]) -> None:
        self._pages = pages

    def read(self, address: int, length: int) -> bytes:
        assert length == PAGE
        if address not in self._pages:
            msg = "Vmm.memory.read(): Failed."
            raise RuntimeError(msg)
        return self._pages[address]


class _Process:
    def __init__(self, name: str, translations: dict[int, int]) -> None:
        self.name = name[:14]
        self.fullname = name
        self.memory = type("M", (), {"virt2phys": lambda _self, va: translations[va]})()


class _Vmm:
    """What the driver asks of ``memprocfs.Vmm``: the physical map, the pages, the PFN database and the processes."""

    def __init__(
        self, ranges: list[tuple[int, int]], pages: dict[int, bytes], pfn: dict[int, dict[str, Any]], processes: dict[int, _Process]
    ) -> None:
        self.maps = type(
            "Maps",
            (),
            {
                "memmap": lambda _self: [[base, length] for base, length in ranges],
                "pfn": lambda _self, frames: {f: pfn[f] for f in frames if f in pfn},
            },
        )()
        self.memory = _Memory(pages)
        self._processes = processes

    def process(self, pid: int) -> _Process:
        if pid not in self._processes:
            msg = f"Vmm.process(): No such process - {pid}."
            raise RuntimeError(msg)
        return self._processes[pid]


def _flat(tmp_path: Path, pages: list[bytes], name: str = "mem.raw") -> tuple[Path, _Vmm]:
    image = tmp_path / name
    image.write_bytes(b"".join(pages))
    memory = {index * PAGE: page for index, page in enumerate(pages)}
    return image, _Vmm([(0, len(pages) * PAGE)], memory, {}, {})


def _distinct(count: int) -> list[bytes]:
    return [bytes([index % 250 + 1]) * PAGE for index in range(count)]


def test_a_flat_image_is_accepted_only_when_every_check_passes(tmp_path: Path) -> None:
    image, vmm = _flat(tmp_path, _distinct(8))

    assert memprocfs_driver.image_layout(image, vmm) == ("flat", None)
    assert memprocfs_driver.physical_address("flat", None, 0x3123) == 0x3123


def test_a_flat_image_is_refused_for_each_check_it_fails(tmp_path: Path) -> None:
    pages = _distinct(8)
    image, vmm = _flat(tmp_path, pages)

    # The size is not the end of the physical map.
    short = _Vmm([(0, 9 * PAGE)], vmm.memory._pages, {}, {})
    assert memprocfs_driver.image_layout(image, short) == ("unmapped", None)
    # The last page of the range does not equal what MemProcFS reads there.
    wrong = _Vmm([(0, 8 * PAGE)], {**vmm.memory._pages, 7 * PAGE: b"\xee" * PAGE}, {}, {})
    assert memprocfs_driver.image_layout(image, wrong) == ("unmapped", None)
    # A range with nothing but zero pages gives nothing to compare, so a flat image cannot be confirmed from it.
    zero_image, zero_vmm = _flat(tmp_path, [b"\0" * PAGE] * 4, "zero.raw")
    assert memprocfs_driver.image_layout(zero_image, zero_vmm) == ("unmapped", None)
    # A signature of a container.
    signed = bytearray(b"".join(pages))
    signed[:4] = b"EMiL"
    image.write_bytes(bytes(signed))
    assert memprocfs_driver.image_layout(image, vmm) == ("unmapped", None)
    # A .vmem is never flat, with or without its metadata, and a .vmsn beside any file settles it too.
    vmem, vmem_vmm = _flat(tmp_path, pages, "other.vmem")
    assert memprocfs_driver.image_layout(vmem, vmem_vmm) == ("unmapped", None)
    raw, raw_vmm = _flat(tmp_path, pages, "beside.raw")
    (tmp_path / "beside.vmsn").write_bytes(b"x")
    assert memprocfs_driver.image_layout(raw, raw_vmm) == ("unmapped", None)


def test_every_range_of_the_physical_map_is_compared_at_both_of_its_ends(tmp_path: Path) -> None:
    pages = _distinct(600)
    image = tmp_path / "mem.raw"
    image.write_bytes(b"".join(pages))
    memory = {index * PAGE: page for index, page in enumerate(pages)}
    ranges = [(0, 300 * PAGE), (300 * PAGE, 300 * PAGE)]

    assert memprocfs_driver.image_layout(image, _Vmm(ranges, memory, {}, {})) == ("flat", None)
    # The last page of the second range is not where the file has it: the first range alone would not show it.
    swapped = {**memory, 599 * PAGE: memory[400 * PAGE], 400 * PAGE: memory[599 * PAGE]}
    assert memprocfs_driver.image_layout(image, _Vmm(ranges, swapped, {}, {})) == ("unmapped", None)


# --- MSO-004: the owner rows -------------------------------------------------------------------------------------------------


def _owner_options(tmp_path: Path, image: Path, positions: list[dict[str, Any]], name: str = "mem.raw") -> argparse.Namespace:
    strings = tmp_path / "strings.jsonl"
    strings.write_text("".join(json.dumps(entry) + "\n" for entry in positions), encoding="utf-8")
    return argparse.Namespace(strings=str(strings), image=str(image), image_name=name, companion=None)


def _owner_rows(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_each_position_gets_the_owner_the_pfn_database_names_and_whether_it_translates_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = _distinct(8)
    image, base = _flat(tmp_path, pages)
    user_va, kernel_va = 0x7FF6_0000_0000, 0xFFFF_F800_0000_0000
    pfn = {
        1: {"pfn": 1, "pid": 2188, "va": user_va, "tp": "Active", "tpex": "ProcPriv"},
        2: {"pfn": 2, "pid": 4, "va": kernel_va, "tp": "Active", "tpex": "-"},
        3: {"pfn": 3, "pid": 0, "va": 0, "tp": "Standby", "tpex": "-"},
        4: {"pfn": 4, "pid": 2188, "va": user_va + 0x1000, "tp": "Active", "tpex": "ProcPriv"},
        5: {"pfn": 5, "pid": 999, "va": user_va, "tp": "Active", "tpex": "ProcPriv"},
    }
    processes = {2188: _Process("spoolsv.exe", {user_va: 1 * PAGE, user_va + 0x1000: 6 * PAGE}), 4: _Process("System", {kernel_va: 2 * PAGE})}
    vmm = _Vmm([(0, 8 * PAGE)], base.memory._pages, pfn, processes)
    positions = [{"file": "mem.raw", "file_offset": offset} for offset in (1 * PAGE + 0x23, 2 * PAGE, 3 * PAGE + 1, 4 * PAGE, 5 * PAGE, 7 * PAGE)]
    positions += [{"file": "pagefile.sys", "file_offset": 0x4000}]

    assert memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, positions)) == 0
    rows = _owner_rows(capsys)

    assert [row["owner"] for row in rows] == ["process", "kernel", "none", "process", "process", "none", "pagefile"]
    assert [row["file_offset"] for row in rows] == [entry["file_offset"] for entry in positions], "in the order given, one row each"
    process = rows[0]
    assert (process["pid"], process["process_name"], process["page_state"], process["page_kind"], process["verified"]) == (
        2188,
        "spoolsv.exe",
        "Active",
        "ProcPriv",
        True,
    )
    assert process["virtual_address"] == user_va + 0x23, "the position inside the page is kept"
    assert (rows[1]["pid"], rows[1]["process_name"], rows[1]["verified"]) == (4, "System", True)
    assert rows[2]["pid"] is None
    assert rows[2]["page_state"] == "Standby"
    assert rows[2]["verified"] is None
    assert rows[3]["verified"] is False, "the claimed (pid, va) translates to another frame"
    assert rows[4]["process_name"] is None, "a process that is gone has no name"
    assert rows[4]["verified"] is None, "and cannot be checked"
    assert rows[5]["owner"] == "none", "the PFN database has no record of the frame"
    assert rows[5]["page_state"] is None
    assert rows[6]["physical_address"] is None
    assert rows[6]["owner"] == "pagefile"


def test_a_page_whose_bytes_differ_from_the_file_is_unmapped_and_a_layout_that_gives_no_address_is_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = _distinct(4)
    image, base = _flat(tmp_path, pages)
    vmm = _Vmm([(0, 4 * PAGE)], {**base.memory._pages, 2 * PAGE: b"\xee" * PAGE}, {}, {})
    positions = [{"file": "mem.raw", "file_offset": 2 * PAGE}, {"file": "mem.raw", "file_offset": 1 * PAGE}]

    memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, positions))
    rows = _owner_rows(capsys)

    assert rows[0]["owner"] == "unmapped"
    assert rows[0]["physical_address"] is None
    assert rows[1]["owner"] == "none"


def test_a_page_with_the_same_bytes_elsewhere_never_changes_the_frame_the_layout_gives(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The reviewer's case: a crash dump whose header shifts the data by 0x2000, and a page that exists at the shifted (flat) address too."""
    image = tmp_path / "mem.dmp"
    pages = _crash_dump(image, [(0, 8)])
    memory = {index * PAGE: page for index, page in enumerate(pages)}
    # The page of physical 0x4000 (file offset 0x6000) also sits at physical 0x6000, which is what a flat reading of the file offset would try:
    # the bytes there are equal too, and the PFN database names another owner for that frame.
    memory[0x6000] = memory[0x4000]
    memory[0x5000] = memory[0x5000]
    pfn = {
        2: {"pfn": 2, "pid": 100, "va": 0x10000, "tp": "Active", "tpex": "ProcPriv"},
        4: {"pfn": 4, "pid": 200, "va": 0x20000, "tp": "Active", "tpex": "ProcPriv"},
        6: {"pfn": 6, "pid": 300, "va": 0x30000, "tp": "Active", "tpex": "ProcPriv"},
    }
    processes = {200: _Process("b.exe", {0x20000: 4 * PAGE}), 300: _Process("c.exe", {0x30000: 6 * PAGE})}
    vmm = _Vmm([(0, 8 * PAGE)], memory, pfn, processes)

    memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, [{"file": "mem.dmp", "file_offset": 0x2000 + 4 * PAGE}], "mem.dmp"))
    [row] = _owner_rows(capsys)

    assert row["physical_address"] == 4 * PAGE, "the header's runs say file 0x6000 is physical 0x4000, whatever else holds the same bytes"
    assert (row["pid"], row["process_name"]) == (200, "b.exe")


def test_the_pfn_database_is_asked_in_batches_and_only_for_frames_that_passed_the_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    count = 2500
    pages = [bytes([index % 250 + 1, index // 250 + 1]) * (PAGE // 2) for index in range(count)]
    image, base = _flat(tmp_path, pages)
    asked: list[int] = []

    class Maps:
        def memmap(self) -> list[list[int]]:
            return [[0, count * PAGE]]

        def pfn(self, frames: list[int]) -> dict[int, dict[str, Any]]:
            asked.append(len(frames))
            return {}

    vmm = _Vmm([(0, count * PAGE)], base.memory._pages, {}, {})
    vmm.maps = Maps()
    positions = [{"file": "mem.raw", "file_offset": index * PAGE} for index in range(count)]

    memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, positions))

    assert asked == [2000, 500]
    assert len(_owner_rows(capsys)) == count


def test_the_owner_subcommand_is_dispatched_and_opens_memprocfs_with_the_arguments_after_the_separator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = _distinct(4)
    image, base = _flat(tmp_path, pages)
    opened: list[list[str]] = []
    closed: list[bool] = []

    class Closing(_Vmm):
        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(memprocfs_driver, "version", lambda _name: "5.19.8")
    monkeypatch.setattr(
        memprocfs_driver, "open_vmm", lambda arguments: opened.append(arguments) or Closing([(0, 4 * PAGE)], base.memory._pages, {}, {})
    )
    strings = tmp_path / "s.jsonl"
    strings.write_text(json.dumps({"file": "mem.raw", "file_offset": 0}) + "\n", encoding="utf-8")

    code = memprocfs_driver.main(
        ["owner", "--strings", str(strings), "--image", str(image), "--image-name", "mem.raw", "--", "-device", str(image), "-waitinitialize"]
    )

    assert code == 0
    assert opened == [["-device", str(image), "-waitinitialize"]]
    assert closed == [True]


# --- review findings of the first code review: ambiguity, zero ranges, verdicts, bounds, separators, companions --------------------


@pytest.mark.parametrize(
    "regions",
    [
        pytest.param([(0, 0, 2), (0x100, 0, 2)], id="same-file-pages-two-physical-ranges"),
        pytest.param([(0, 0, 2), (0, 2, 2)], id="same-physical-range-twice"),
        pytest.param([(0, 0, 3), (0x100, 2, 2)], id="overlap-in-the-file"),
        pytest.param([(0, 0, 3), (2, 3, 2)], id="overlap-in-physical-memory"),
        pytest.param([(0, 0, 9)], id="past-the-end-of-the-file"),
        pytest.param([(0, 0, 0)], id="empty-region"),
    ],
)
def test_regions_that_do_not_give_one_map_are_not_usable_metadata(tmp_path: Path, regions: list[tuple[int, int, int]]) -> None:
    image = tmp_path / "mem.vmem"
    image.write_bytes(b"\1" * (4 * PAGE))
    _vmware_meta(tmp_path / "mem.vmsn", regions)

    assert memprocfs_driver.vmware_segments(image, memprocfs_owner.companion_file(image)) is None
    assert memprocfs_driver.image_layout(image, _Vmm([(0, 4 * PAGE)], {}, {}, {}), memprocfs_owner.companion_file(image)) == ("unmapped", None)


def test_a_range_whose_two_ends_are_zero_is_read_whole_and_only_an_entirely_zero_range_is_left_out(tmp_path: Path) -> None:
    ends = 256
    pages = [bytes([1]) * PAGE] * 4 + [b"\0" * PAGE] * (2 * ends) + [bytes([2]) * PAGE] + [b"\0" * PAGE] * 5
    zero_range = [b"\0" * PAGE] * 3
    image = tmp_path / "mem.raw"
    image.write_bytes(b"".join([*pages, *zero_range]))
    memory = {index * PAGE: page for index, page in enumerate([*pages, *zero_range])}
    # Two ranges: the first holds data only in its interior (both of its 256-page ends are zero); the second is entirely zero.
    interior = (4 + 2 * ends + 6) * PAGE
    ranges = [(0, interior), (interior, 3 * PAGE)]

    assert memprocfs_driver.image_layout(image, _Vmm(ranges, memory, {}, {})) == ("flat", None)
    # The interior page of the first range differs from what MemProcFS reads: the range is not established, whatever its ends say.
    wrong = {**memory, (4 + 2 * ends) * PAGE: bytes([9]) * PAGE}
    assert memprocfs_driver.image_layout(image, _Vmm(ranges, wrong, {}, {})) == ("unmapped", None)
    # A physical map whose every range is zero compares nothing, so nothing is established.
    zeros = tmp_path / "zeros.raw"
    zeros.write_bytes(b"\0" * (4 * PAGE))
    assert memprocfs_driver.image_layout(zeros, _Vmm([(0, 4 * PAGE)], {}, {}, {})) == ("unmapped", None)


def test_a_known_process_whose_address_does_not_translate_keeps_its_name_and_the_verdict_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = _distinct(4)
    image, base = _flat(tmp_path, pages)
    kernel_va = 0xFFFF_F800_0000_0000
    pfn = {1: {"pfn": 1, "pid": 4, "va": kernel_va, "tp": "Active", "tpex": "-"}}
    vmm = _Vmm([(0, 4 * PAGE)], base.memory._pages, pfn, {4: _Process("System", {})})

    memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, [{"file": "mem.raw", "file_offset": PAGE}]))
    [row] = _owner_rows(capsys)

    assert (row["owner"], row["process_name"], row["verified"]) == ("kernel", "System", None)


def test_a_position_past_the_image_or_in_its_last_partial_page_is_unmapped_and_does_not_stop_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = _distinct(4)
    image, base = _flat(tmp_path, pages)
    image.write_bytes(image.read_bytes() + b"\2" * 100)  # a last partial page the physical map does not describe
    vmm = _Vmm([(0, 4 * PAGE)], base.memory._pages, {}, {})
    positions = [
        {"file": "mem.raw", "file_offset": 2**63 - 1},
        {"file": "mem.raw", "file_offset": 4 * PAGE + 10},
        {"file": "mem.raw", "file_offset": PAGE},
    ]

    # The partial page makes the size differ from the end of the map, so a raw image is not confirmed at all: every position is unmapped, none fails.
    memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, positions))
    rows = _owner_rows(capsys)

    assert [row["owner"] for row in rows] == ["unmapped", "unmapped", "unmapped"]
    image.write_bytes(b"".join(pages))
    memprocfs_driver.owner(vmm, _owner_options(tmp_path, image, positions))
    rows = _owner_rows(capsys)
    assert [row["owner"] for row in rows] == ["unmapped", "unmapped", "none"], "past the end of a confirmed image there is no page to compare"


def test_a_file_name_with_a_unicode_line_separator_is_one_line_of_the_strings_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    name = "mem\u2028image.raw"
    image, base = _flat(tmp_path, _distinct(4), name)
    vmm = _Vmm([(0, 4 * PAGE)], base.memory._pages, {}, {})
    strings = tmp_path / "strings.jsonl"
    write_strings_file([{"file": name, "file_offset": PAGE}], strings)

    options = argparse.Namespace(strings=str(strings), image=str(image), image_name=name, companion=None)
    assert memprocfs_driver.owner(vmm, options) == 0

    [row] = _owner_rows(capsys)
    assert (row["file"], row["owner"]) == (name, "none")


def test_a_crash_dump_whose_header_runs_overlap_in_physical_memory_is_unmapped(tmp_path: Path) -> None:
    image = tmp_path / "mem.dmp"
    _crash_dump(image, [(1, 2), (2, 2)])  # pages 1-2 and 2-3: physical page 2 would belong to two places in the file

    assert memprocfs_driver.crash_dump_segments(image) is None


def test_only_the_companion_the_driver_will_read_is_verified_and_the_driver_is_given_that_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, case_dir = _case(tmp_path)
    memory_dir = tmp_path / "evidence" / ARTIFACT_ID
    (memory_dir / "memory.raw").rename(memory_dir / "memory.vmem")
    (memory_dir / "memory.vmss").write_bytes(b"chosen")
    (memory_dir / "memory.vmsn").write_bytes(b"not chosen")
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(memory_dir)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    operation_id = _accept(context, monkeypatch, strings=[{"file": "memory.vmem", "file_offset": 0x1000}])
    _plan(context, [_row(file="memory.vmem")])
    verified: list[list[str]] = []
    real = adhoc_worker.verify_files

    def spy(target: Any, files: list[Path], *args: Any) -> dict[Path, str]:  # noqa: ANN401
        verified.append(sorted(path.name for path in files))
        return real(target, files, *args)

    monkeypatch.setattr(adhoc_worker, "verify_files", spy)

    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    assert ["memory.vmem", "memory.vmss", "pagefile.sys"] in verified
    command, _strings = _launches(context)
    assert command[command.index("--companion") + 1] == str(memory_dir / "memory.vmss")


def test_a_companion_beside_a_raw_image_is_not_hashed_and_the_driver_is_given_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    memory_dir = tmp_path / "evidence" / ARTIFACT_ID
    (memory_dir / "memory.vmsn").write_bytes(b"beside a raw image")
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(memory_dir)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    operation_id = _accept(context, monkeypatch)
    _plan(context, [_row()])

    assert _run(context, case_dir, operation_id).end is AdhocJobEnd.COMPLETED
    command, _strings = _launches(context)
    assert "--companion" not in command
    assert memprocfs_owner.companion_file(memory_dir / "memory.raw") is None


def test_a_companion_that_leads_out_of_the_artifact_is_refused_before_the_driver_is_launched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _case(tmp_path)
    memory_dir = tmp_path / "evidence" / ARTIFACT_ID
    (memory_dir / "memory.raw").rename(memory_dir / "memory.vmem")
    outside = tmp_path / "outside.vmsn"
    outside.write_bytes(b"outside the artifact")
    (memory_dir / "memory.vmsn").symlink_to(outside)
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(memory_dir)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    operation_id = _accept(context, monkeypatch, strings=[{"file": "memory.vmem", "file_offset": 0x1000}])
    _plan(context, [_row(file="memory.vmem")])

    result = _run(context, case_dir, operation_id)

    assert result.end is AdhocJobEnd.FAILED
    assert _launches(context) == [], "the driver was never started"
