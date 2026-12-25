# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""BST-028..033: compressed memory images expanded into pstrings, and what their physical offsets change (ADR-0227).

The kdump and AVML files here are built by this module; pstrings and the LeechCore driver are stand-ins. One real hibernation file
was read by hand (BST-034); a real compressed AVML image was compared with its LiME twin (chapter 12); a real LZO kdump has not been read (docs/design/12-open-issues.md).
"""

from __future__ import annotations

import json
import os
import sqlite3
import struct
import sys
import textwrap
import zlib
from contextlib import closing
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from dissect.util.compression import lzo
from dissect.util.hash import crc32c

from atoami.core.adhoc_jobs import result_jsonl_path
from atoami.runners.base import RunContext
from atoami.runners.strings.expand import ExpandError, container_of, expanded_files, open_expansion
from atoami.runners.strings.pstrings import PstringsRunner
from atoami.vocabulary import ArtifactType
from tests import test_adhoc_worker, test_mcp_adhoc_memory, test_mcp_search_strings, test_memprocfs_owner

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in tools are shebang scripts")

PAGE = 4096


def _page(text: bytes) -> bytes:
    return (b"\0" * 16 + text).ljust(PAGE, b"\0")


#: Page frame -> content: two runs (frames 1-2 and 5), with frames 0, 3 and 4 not in the dump.
PAGES = {1: _page(b"FIRST_PAGE_STRING"), 2: _page(b"SECOND_PAGE_STRING"), 5: _page(b"FIFTH_PAGE_STRING")}
RANGES = [(PAGE, 2 * PAGE), (5 * PAGE, PAGE)]
CONTENT = b"".join(PAGES[frame] for frame in sorted(PAGES))


def _lzo(data: bytes) -> bytes:
    """An LZO1X stream of a page that ends in zeros: the bytes up to the first of them, then one match over the rest."""
    head = data.rstrip(b"\0") + b"\0"
    zeros, last = divmod(len(data) - len(head) - 33 - 1, 255)
    return bytes([17 + len(head)]) + head + b"\x20" + b"\0" * zeros + bytes([last + 1]) + b"\0\0" + b"\x11\0\0"


def _kdump(*, codec: str = "zlib", status: int = 0, split: int = 0, flags: int | None = None) -> bytes:
    pack: dict[str, tuple[int, Callable[[bytes], bytes]]] = {
        "zlib": (1, zlib.compress),
        "lzo": (2, _lzo),
        "raw": (0, lambda data: data),
    }
    page_flags, compress = pack[codec]
    frames = max(PAGES) + 1
    header = bytearray(PAGE)
    header[:8] = b"KDUMP   "
    struct.pack_into("<i", header, 8, 6)
    struct.pack_into("<IiiII", header, 424, status, PAGE, 1, 2, frames)
    sub = bytearray(PAGE)
    struct.pack_into("<i", sub, 12, split)
    struct.pack_into("<Q", sub, 96, frames)
    bitmap = bytearray(PAGE)
    for frame in PAGES:
        bitmap[frame // 8] |= 1 << (frame % 8)
    table = bytearray()
    data = bytearray()
    start = 4 * PAGE + len(PAGES) * 24
    for frame in sorted(PAGES):
        packed = compress(PAGES[frame])
        table += struct.pack("<qIIQ", start + len(data), len(packed), page_flags if flags is None else flags, 0)
        data += packed
    return bytes(header + sub + bitmap + bitmap + table + data)


def _flattened(plain: bytes, record: int = 1000) -> bytes:
    out = bytearray(b"makedumpfile".ljust(16, b"\0") + struct.pack(">qq", 1, 1)).ljust(PAGE, b"\0")
    # The records may come in any order of the places they fill.
    for offset in reversed(range(0, len(plain), record)):
        piece = plain[offset : offset + record]
        out += struct.pack(">qq", offset, len(piece)) + piece
    return bytes(out + struct.pack(">qq", -1, -1))


def _huge_bitmaps(dump: bytes) -> bytes:
    """The same dump with a header that claims bitmaps and page frames far beyond what the file holds."""
    changed = bytearray(dump)
    struct.pack_into("<iI", changed, 436, 0x7FFF_FFFE, 0xFFFF_FFFF)  # bitmap_blocks, max_mapnr
    struct.pack_into("<Q", changed, PAGE + 96, 1 << 42)  # max_mapnr_64
    return bytes(changed)


def _varint(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:  # noqa: PLR2004
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes(out + bytes([value]))


def _chunk(kind: int, body: bytes) -> bytes:
    return bytes([kind]) + len(body).to_bytes(3, "little") + body


def _crc(data: bytes) -> bytes:
    """The masked CRC-32C of the framing format."""
    value = crc32c.crc32c(data)
    return ((((value >> 15) | (value << 17)) + 0xA282EAD8) & 0xFFFFFFFF).to_bytes(4, "little")


def _snappy_literals(data: bytes) -> bytes:
    return _varint(len(data)) + bytes([61 << 2]) + (len(data) - 1).to_bytes(2, "little") + data


def _avml_block(start: int, data: bytes, *, version: int = 2, declared: int | None = None, identified: bool = True, damaged: bool = False) -> bytes:
    stream = _chunk(0xFF, b"sNaPpY") if identified else b""
    stream += _chunk(0x00, (bytes(4) if damaged else _crc(data[:PAGE])) + _snappy_literals(data[:PAGE]))
    if len(data) > PAGE:
        stream += _chunk(0x80, b"skip me") + _chunk(0x01, _crc(data[PAGE:]) + data[PAGE:])
    header = struct.pack("<4sIQQQ", b"AVML", version, start, start + len(data) - 1, 0)
    return header + stream + struct.pack("<Q", len(stream) if declared is None else declared)


def _avml(**options: Any) -> bytes:  # noqa: ANN401
    return _avml_block(PAGE, PAGES[1] + PAGES[2], **options) + _avml_block(5 * PAGE, PAGES[5])


def _expand(tmp_path: Path, content: bytes) -> tuple[str, list[tuple[int, int]], bytes]:
    image = tmp_path / "image.dmp"
    image.write_bytes(content)
    container = container_of(image, image=image)
    assert container is not None
    with open_expansion(image, container) as expansion:
        return container, expansion.ranges, b"".join(expansion.chunks())


# --- BST-028, BST-029 ------------------------------------------------------------------------------------------------


def test_the_lzo_stream_these_tests_build_is_one() -> None:
    assert len(_lzo(PAGES[1])) < PAGE
    assert lzo.decompress(_lzo(PAGES[1]), False, PAGE) == PAGES[1]  # noqa: FBT003


@pytest.mark.parametrize("codec", ["zlib", "lzo", "raw"])
@pytest.mark.parametrize("wrap", [bytes, _flattened], ids=["diskdump", "flattened"])
def test_bst_028_a_kdump_gives_its_pages_by_physical_range(tmp_path: Path, codec: str, wrap: Callable[[bytes], bytes]) -> None:
    assert _expand(tmp_path, wrap(_kdump(codec=codec))) == ("kdump", RANGES, CONTENT)


def test_bst_029_avml_gives_its_blocks_by_physical_range(tmp_path: Path) -> None:
    assert _expand(tmp_path, _avml()) == ("avml", RANGES, CONTENT)


# --- BST-030 ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_kdump(flags=0x4), id="snappy-pages"),
        pytest.param(_kdump(flags=0x20), id="zstd-pages"),
        pytest.param(_kdump(split=1), id="split"),
        pytest.param(_kdump(status=0x8), id="incomplete"),
        pytest.param(_kdump()[:-5], id="cut-short"),
        pytest.param(_flattened(_kdump())[:-200], id="flattened-cut-short"),
        pytest.param(b"KDUMP   " + b"\0" * 100, id="header-cut-short"),
        pytest.param(_kdump(codec="raw", flags=1), id="does-not-decompress"),
        pytest.param(_avml(version=3), id="avml-version"),
        pytest.param(b"AVML\x02", id="avml-header-cut-short"),
        pytest.param(_avml()[:-3], id="avml-cut-short"),
        pytest.param(_avml(declared=1), id="avml-trailer"),
        pytest.param(_huge_bitmaps(_kdump()), id="bitmaps-past-the-end"),
        pytest.param(_flattened(_huge_bitmaps(_kdump())), id="flattened-bitmaps-past-the-end"),
        pytest.param(_avml(damaged=True), id="avml-crc"),
        pytest.param(_avml(identified=False), id="avml-no-stream-identifier"),
        pytest.param(_avml_block(0, bytes(PAGE) + bytes(65537)), id="avml-chunk-too-large"),
        pytest.param(_kdump(codec="raw", flags=1).replace(PAGES[1], zlib.compress(bytes(1 << 20)).ljust(PAGE, b"\0")), id="zlib-larger-than-a-page"),
        pytest.param(_avml_block(5 * PAGE, PAGES[5]) + _avml_block(PAGE, PAGES[1]), id="out-of-order"),
        pytest.param(_avml_block(PAGE, PAGES[1] + PAGES[2]) + _avml_block(2 * PAGE, PAGES[5]), id="overlap"),
    ],
)
def test_bst_030_what_cannot_be_expanded_is_refused(tmp_path: Path, content: bytes) -> None:
    with pytest.raises(ExpandError):
        _expand(tmp_path, content)


# --- the runner ------------------------------------------------------------------------------------------------------


#: Reads a file or standard input with its segments, and writes the pstrings TSV of the runs of capitals in it.
_FAKE_PSTRINGS = textwrap.dedent(
    """\
    #!{python}
    import pathlib, re, sys

    args = sys.argv[1:]
    if args == ["--version"]:
        print("pstrings 0")
        sys.exit(0)
    out = args[args.index("-o") + 1]
    if "--segments" in args:
        data = sys.stdin.buffer.read()
        table = [line.split("\\t") for line in pathlib.Path(args[args.index("--segments") + 1]).read_text().splitlines()]
        pieces, used = [], 0
        for base, length, _ in table:
            pieces.append((int(base), data[used : used + int(length)]))
            used += int(length)
        assert used == len(data), (used, len(data))
    else:
        pieces = [(0, pathlib.Path(args[-1]).read_bytes())]
    with open(out, "w", newline="") as sink:
        for base, piece in pieces:
            for found in re.finditer(rb"[A-Z_]{{8,}}", piece):
                sink.write(f"{{base + found.start():020d}}\\tASCII\\t{{found.group().decode()}}\\n")
    """,
)

#: Stands for the venv's Python running the driver's ``hibernation``.
_FAKE_DRIVER = textwrap.dedent(
    """\
    #!{python}
    import json, pathlib, sys, time

    here = pathlib.Path(__file__)
    mode = here.with_name("driver-mode").read_text()
    args = sys.argv[1:]
    if "store-pages" in args:  # no compressed-memory pages here; test_compressed_store_strings.py covers them
        print(json.dumps({{"pages": 0, "candidates": 0, "unread": 0, "listed": 1, "unlisted": []}}))
        sys.exit(0)
    with here.with_name("driver-launches").open("a") as log:
        log.write(json.dumps(args) + "\\n")
    memory = bytes(4096) + b"HIBERNATED_STRING".ljust(4096, b"\\0")
    if mode == "slow-read" and "--read" not in args:
        time.sleep(0.8)
    if mode == "cannot-open":
        sys.exit("DEVICE: HIBR: ERROR: Failed opening file")
    if "--read" not in args:
        print(len(memory))
    elif mode == "unreadable-page":
        sys.stdout.buffer.write(memory[:4096])
        sys.exit("TypeError: LeechCore.Read: failed")
    elif mode == "slow-read":
        time.sleep(0.8)
        sys.stdout.buffer.write(memory)
    elif mode == "short":
        sys.stdout.buffer.write(memory[:5000])
    else:
        sys.stdout.buffer.write(memory)
    """,
)


def _tool(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body.format(python=sys.executable), encoding="utf-8")
    path.chmod(0o755)
    return path


class _Run:
    def __init__(self, tmp_path: Path, files: dict[str, bytes]) -> None:
        self.artifact = tmp_path / "memory"
        self.artifact.mkdir()
        for name, content in files.items():
            (self.artifact / name).write_bytes(content)
        self.tools = tmp_path / "tools"
        self.pstrings = _tool(self.tools, "pstrings", _FAKE_PSTRINGS)
        self.driver = _tool(self.tools, "python", _FAKE_DRIVER)
        self.mode("ok")
        self.context = RunContext(
            host_id="H", artifact_id="memory_dir-001", artifact_type=ArtifactType.MEMORY_DIR, capability="binary_strings", output_dir=tmp_path / "out"
        )
        self.context.memprocfs_path = self.driver

    def mode(self, mode: str) -> None:
        (self.tools / "driver-mode").write_text(mode)

    def launches(self) -> list[list[str]]:
        log = self.tools / "driver-launches"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def run(self) -> None:
        PstringsRunner().run(context=self.context, tool_path=self.pstrings, artifact_path=self.artifact)

    def rows(self) -> dict[str, tuple[str, str | None, list[tuple[int, str]]]]:
        capability = self.context.output_dir / "binary_strings"
        with closing(sqlite3.connect(capability / "normalized.sqlite")) as conn:
            found = conn.execute("SELECT file, offset_space, container, raw_file FROM records").fetchall()
        return {
            file: (space, container, [(int(line.split("\t")[0]), line.split("\t")[2]) for line in (capability / raw).read_text().splitlines()])
            for file, space, container, raw in found
        }


@posix_only
def test_the_runner_stores_physical_offsets_for_an_expanded_image_and_file_offsets_for_the_rest(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"guest.dmp": _kdump(), "pagefile.sys": b"..PAGEFILE_STRING.."})

    run.run()

    assert run.rows() == {
        "guest.dmp": (
            "physical",
            "kdump",
            [(PAGE + 16, "FIRST_PAGE_STRING"), (2 * PAGE + 16, "SECOND_PAGE_STRING"), (5 * PAGE + 16, "FIFTH_PAGE_STRING")],
        ),
        "pagefile.sys": ("file", None, [(2, "PAGEFILE_STRING")]),
    }
    assert run.context.warnings == []


@posix_only
def test_a_main_image_that_cannot_be_expanded_fails_the_task_and_is_not_read_as_it_is(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"guest.dmp": _kdump(flags=0x20), "pagefile.sys": b"..PAGEFILE_STRING.."})

    with pytest.raises(ValueError, match=r"E_PARSE_FAILED: guest.dmp \(kdump\).*zlib and LZO"):
        run.run()

    assert not (run.context.output_dir / "binary_strings" / "normalized.sqlite").exists()


HIBERFIL = b"HIBR" + b"\0" * 100


def _hiberfil_warnings(run: _Run) -> list[str]:
    """Without a runnable MemProcFS the compressed-memory pages are warned about too; that is tested on its own."""
    return [warning for warning in run.context.warnings if not warning.startswith("W_MEMORY_COMPRESSED_STORE_NOT_SCANNED")]


@posix_only
def test_bst_031_a_hibernation_file_is_read_through_the_driver_by_physical_address(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": HIBERFIL})

    run.run()

    assert run.rows()["hiberfil.sys"] == ("physical", "hibernation", [(PAGE, "HIBERNATED_STRING")])
    assert run.rows()["mem.raw"][:2] == ("file", None)
    assert [argv[-1] for argv in run.launches()] == [str(run.artifact / "hiberfil.sys"), "--read"]
    assert run.launches()[0][2:4] == ["hibernation", "--file"]


@posix_only
@pytest.mark.parametrize(
    ("mode", "content", "memprocfs", "reason"),
    [
        ("cannot-open", HIBERFIL, True, "could not open it"),
        ("unreadable-page", HIBERFIL, True, "could not read it"),
        ("short", HIBERFIL, True, "5000 of 8192 bytes"),
        ("ok", b"\0" * 100, True, "signature"),
        ("ok", HIBERFIL, False, "tools.memprocfs"),
    ],
)
def test_bst_031_a_hibernation_file_beside_the_image_that_fails_is_left_out_with_a_warning(
    tmp_path: Path, mode: str, content: bytes, memprocfs: bool, reason: str
) -> None:
    run = _Run(tmp_path, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": content})
    run.mode(mode)
    if not memprocfs:
        run.context.memprocfs_path = None

    run.run()

    assert list(run.rows()) == ["mem.raw"]
    (warning,) = _hiberfil_warnings(run)
    assert warning.startswith("W_MEMORY_HIBERFIL_NOT_SCANNED: hiberfil.sys (hibernation)")
    assert reason in warning
    if content[:4] != b"HIBR":
        assert run.launches() == [], "LeechCore is not asked about a file without the signature"


@posix_only
def test_mpf_032_a_hiberfil_whose_device_string_does_not_fit_is_left_out_with_a_warning(tmp_path: Path) -> None:
    deep = tmp_path / ("d" * 220)
    deep.mkdir()
    run = _Run(deep, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": HIBERFIL})

    run.run()

    assert list(run.rows()) == ["mem.raw"]
    (warning,) = run.context.warnings
    assert warning.startswith("W_MEMORY_HIBERFIL_NOT_SCANNED: hiberfil.sys (hibernation)")
    assert "LeechCore takes fewer than 260" in warning
    assert run.launches() == []


@posix_only
@pytest.mark.parametrize(("memprocfs", "code"), [(True, "E_PARSE_FAILED"), (False, "E_CONFIG_TOOL_MEMPROCFS_REQUIRED")])
def test_bst_031_a_hibernation_main_image_that_fails_fails_the_task(tmp_path: Path, memprocfs: bool, code: str) -> None:
    run = _Run(tmp_path, {"saved.dmp": HIBERFIL})
    run.mode("cannot-open")
    if not memprocfs:
        run.context.memprocfs_path = None

    with pytest.raises(ValueError, match=code):
        run.run()


@posix_only
def test_bst_032_a_hiberfil_that_swap_files_names_is_a_page_file_scanned_once(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": b"..NAMED_AS_SWAP.."})
    run.context.swap_files = {"C:\\pagefile.sys": "hiberfil.sys"}

    run.run()

    assert run.rows()["hiberfil.sys"] == ("file", None, [(2, "NAMED_AS_SWAP")])
    assert run.launches() == []
    assert expanded_files(run.artifact, resolve=lambda path: path, swap_files=run.context.swap_files) == ("mem.raw", frozenset())


@posix_only
def test_bst_031_a_driver_that_cannot_be_started_costs_only_its_file(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": HIBERFIL})
    run.driver.chmod(0o644)

    run.run()

    assert list(run.rows()) == ["mem.raw"]
    (warning,) = _hiberfil_warnings(run)
    assert "could not be started" in warning


@posix_only
def test_bst_031_one_timeout_covers_the_whole_of_an_expanded_file(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": HIBERFIL})
    run.mode("slow-read")  # the question and the reading each take less than the limit, and together more
    run.context.runner_config = SimpleNamespace(pstrings=SimpleNamespace(jobs=1, timeout_seconds=1.2))  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="E_TOOL_TIMEOUT"):
        run.run()


@posix_only
def test_bst_031_a_hiberfil_that_cannot_be_read_costs_only_itself(tmp_path: Path) -> None:
    run = _Run(tmp_path, {"mem.raw": b"..RAW_IMAGE_STRING..", "hiberfil.sys": HIBERFIL})
    (run.artifact / "hiberfil.sys").chmod(0)
    if os.access(run.artifact / "hiberfil.sys", os.R_OK):
        pytest.skip("this user reads any file")

    run.run()

    assert list(run.rows()) == ["mem.raw"]
    (warning,) = run.context.warnings
    assert "cannot be read" in warning


# --- BST-032: the owner lookups --------------------------------------------------------------------------------------


def test_bst_032_string_owner_answers_unmapped_for_a_hiberfil_and_asks_the_driver_only_about_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import yaml  # noqa: PLC0415

    from atoami.core.case import _sha256_for_path  # noqa: PLC0415

    owner = test_memprocfs_owner
    context, case_dir = owner._case(tmp_path)  # noqa: SLF001
    evidence = tmp_path / "evidence" / owner.ARTIFACT_ID
    (evidence / "hiberfil.sys").write_bytes(HIBERFIL)
    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(evidence)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    positions = [{"file": "hiberfil.sys", "file_offset": 0x5123}, {"file": owner.IMAGE, "file_offset": 0x5123}]
    owner._plan(context, [owner._row()])  # noqa: SLF001
    operation_id = owner._accept(context, monkeypatch, strings=positions)  # noqa: SLF001

    owner._run(context, case_dir, operation_id)  # noqa: SLF001

    assert [(row["file"], row["owner"], row["physical_address"]) for row in owner._stored(case_dir, operation_id)] == [  # noqa: SLF001
        ("hiberfil.sys", "unmapped", None),
        (owner.IMAGE, "process", "0x0000000000005123"),
    ]
    (asked,) = [entry["strings"] for entry in owner._launches(context) if isinstance(entry, dict)]  # noqa: SLF001
    assert "hiberfil.sys" not in asked


def test_bst_032_with_a_compressed_main_image_neither_tool_is_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, root = test_adhoc_worker._memory_case(tmp_path)  # noqa: SLF001
    (root / "mem.raw").write_bytes(_kdump())
    test_adhoc_worker._write_table(case_dir, [test_adhoc_worker._pagefile_row()])  # noqa: SLF001
    _register_again(case_dir, root)
    positions = [{"file": "mem.raw", "file_offset": 4096}, {"file": "pagefile.sys", "file_offset": 8}]
    vol = test_adhoc_worker._fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "exit_code": 1})  # noqa: SLF001
    test_adhoc_worker._accept(case_dir, "op-1", tool="string_mappings.StringMappings", args={"strings": positions})  # noqa: SLF001

    result = test_adhoc_worker._run(case_dir, "op-1", tmp_path, vol)  # noqa: SLF001

    assert result.error_code is None
    stored = [json.loads(line) for line in result_jsonl_path(case_dir, "op-1").read_text(encoding="utf-8").splitlines()]
    assert [(row["file"], row["file_offset"], row["owner"], row["physical_address"]) for row in stored] == [
        ("mem.raw", 4096, None, None),
        ("pagefile.sys", 8, None, None),
    ]
    assert not (tmp_path / "pid").exists(), "Volatility was not started"


def _register_again(case_dir: Path, root: Path) -> None:
    import yaml  # noqa: PLC0415

    from atoami.core.case import _sha256_for_path  # noqa: PLC0415

    manifest = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    manifest["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(root)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def test_bst_032_string_mappings_over_a_compressed_image_is_accepted_without_a_warm_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mcp = test_mcp_adhoc_memory
    context, _ = mcp._memory_case(tmp_path, warmup=False)  # noqa: SLF001
    image = tmp_path / "evidence" / mcp.ARTIFACT_ID / "memory.raw"
    arguments = mcp._arguments(tool="string_mappings.StringMappings", args={"strings": [{"file": image.name, "file_offset": 1}]})  # noqa: SLF001

    with monkeypatch.context() as patched:
        mcp._spawn_with(patched, "idle")  # noqa: SLF001
        refused = mcp._failure(lambda: mcp._start(context, arguments))  # noqa: SLF001
        image.write_bytes(_kdump())
        accepted = mcp._start(context, arguments)  # noqa: SLF001

    assert refused.error_object.error_code == "E_ADHOC_MEMORY_NOT_ANALYZED"
    assert accepted.operation_id


# --- BST-033: search_strings -----------------------------------------------------------------------------------------


def test_bst_033_only_items_with_a_physical_offset_say_so_and_ranges_pass_the_size_of_the_file(tmp_path: Path) -> None:
    search = test_mcp_search_strings
    cases = tmp_path / "cases"
    cases.mkdir()
    case_dir = search._case(cases)  # noqa: SLF001
    far = 1 << 33
    rows = [
        search._tsv(case_dir, "WS01", "mem-001", 1, "mem.raw", [(5, "ASCII", "needle in the file")]),  # noqa: SLF001
        search._tsv(case_dir, "WS01", "mem-001", 2, "hiberfil.sys", [(far, "ASCII", "needle in memory")]),  # noqa: SLF001
    ]
    for row, space in zip(rows, ("file", "physical"), strict=True):
        row["offset_space"] = space
    for name in ("mem.raw", "hiberfil.sys"):
        (tmp_path / "evidence" / "WS01" / "mem-001" / name).write_bytes(b"")
    search.write_store(case_dir, "WS01", "mem-001", search.CAPABILITY, rows, source=search.PSTRINGS)
    context = search._context(cases, tmp_path, rg=None)  # noqa: SLF001

    def in_range(path: str) -> list[dict[str, Any]]:
        body = search._search(context, artifact_id="mem-001", path=path, offset_from=0, offset_to=far)  # noqa: SLF001
        return body["items"]

    (physical,) = in_range("hiberfil.sys")
    (plain,) = in_range("mem.raw")
    assert (physical["offset"], physical["offset_space"]) == (far, "physical")
    assert "offset_space" not in plain
