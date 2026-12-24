# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""The strings of the compressed-memory pages and their owners (14章 BST-035, BST-036, ADR-0232).

The driver's collection is run against a stand-in MemProcFS; the Runner against a stand-in driver and pstrings.
"""

# ruff: noqa: S101

from __future__ import annotations

import sqlite3
import textwrap
from contextlib import closing
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.memory.memprocfs_driver import driver
from atoami.runners.strings import owners as owners_module
from atoami.runners.strings.owners import OwnersError, check_owners, owners_of
from tests.test_compressed_memory_strings import HIBERFIL, _Run, _tool, posix_only

if TYPE_CHECKING:
    from pathlib import Path

PAGE = 4096


def _page(text: bytes) -> bytes:
    return text.ljust(PAGE, b"\0")


class _Process:
    def __init__(
        self,
        pid: int,
        name: str,
        pages: dict[int, bytes | None],
        *,
        proto: tuple[int, ...] = (),
        broken_after: int | None = None,
        resident: tuple[int, ...] = (),
        ppid: int = 500,
    ) -> None:
        self.pid, self.name, self.ppid = pid, name, ppid
        self._pages = pages
        self._proto, self._broken_after, self._resident = proto, broken_after, resident
        self.maps = SimpleNamespace(vad=self._vad, vad_ex=self._vad_ex)
        self.memory = SimpleNamespace(read=self._read)

    def _vad(self) -> list[dict[str, int]]:
        if self._broken_after == 0:
            msg = "ProcessMaps.vad(): Failed."
            raise RuntimeError(msg)
        return [{"cvadex-pages": len(self._pages)}]

    def _vad_ex(self, offset: int, count: int) -> list[dict[str, Any]]:
        if self._broken_after is not None and offset >= self._broken_after:
            msg = "ProcessMaps.vad_ex(): Failed."
            raise RuntimeError(msg)
        entries = []
        for address in list(self._pages)[offset : offset + count]:
            if address in self._resident:
                entries.append({"va": address, "tp": "H", "proto-tp": "-"})
            elif address in self._proto:
                entries.append({"va": address, "tp": "P", "proto-tp": "C"})
            else:
                entries.append({"va": address, "tp": "C", "proto-tp": "-"})
        return entries

    def _read(self, address: int, length: int) -> bytes:
        data = self._pages[address]
        if data is None:
            msg = "ProcessMemory.read(): Failed."
            raise RuntimeError(msg)
        assert length == PAGE
        return data


def _collect(tmp_path: Path, *processes: _Process) -> tuple[dict[str, Any], bytes, list[str]]:
    report = driver.store_pages(SimpleNamespace(process_list=lambda: list(processes)), tmp_path / "pages", tmp_path / "owners")
    return report, (tmp_path / "pages").read_bytes(), (tmp_path / "owners").read_text(encoding="utf-8").splitlines()


def _line(page: int, pid: int, address: int, name: str) -> str:
    return f"{page * PAGE:020d}\t{pid}\t{address}\t{name}"


def test_bst_036_equal_pages_are_one_page_with_every_owner_in_order(tmp_path: Path) -> None:
    shared, other = _page(b"SHARED_CONTENT"), _page(b"OTHER_CONTENT")
    report, pages, owners = _collect(
        tmp_path,
        _Process(20, "second\x01.exe", {0x9000: shared, 0x1000: other}, proto=(0x9000,)),
        _Process(4, "first.exe", {0x5000: shared, 0x3000: shared, 0x7000: _page(b"RESIDENT_PAGE")}, resident=(0x7000,)),
    )

    assert pages == shared + other, "one page per content, in the order first met; a resident page is not of the store"
    assert owners == [
        _line(0, 4, 0x3000, "first.exe"),
        _line(0, 4, 0x5000, "first.exe"),
        _line(0, 20, 0x9000, "second .exe"),
        _line(1, 20, 0x1000, "second .exe"),
    ]
    assert report == {"pages": 2, "candidates": 4, "unread": 0, "listed": 2, "unlisted": []}


def test_bst_036_unread_and_zero_pages_are_counted_and_an_unlisted_process_is_named(tmp_path: Path) -> None:
    content = _page(b"READ_BEFORE_THE_FAILURE")
    report, pages, owners = _collect(
        tmp_path,
        _Process(1, "gone.exe", {0x1000: None, 0x2000: bytes(PAGE), 0x3000: b"short"}),
        _Process(2, "explorer.exe", {0x1000: content}, broken_after=0),
        _Process(3, "half.exe", dict.fromkeys(range(0x1000, 0x1000 + (driver._ENTRY_BATCH + 1) * PAGE, PAGE), content), broken_after=1),
    )

    assert pages == content, "what was read of a process before its listing failed is kept"
    assert len(owners) == driver._ENTRY_BATCH
    assert report["unread"] == 3
    assert report["listed"] == 1
    assert report["unlisted"] == [{"pid": 2, "name": "explorer.exe"}, {"pid": 3, "name": "half.exe"}]


@pytest.mark.parametrize("batches", [0, 1], ids=["first", "later"])
def test_bst_036_an_empty_batch_before_the_announced_pages_is_an_unfinished_listing(tmp_path: Path, batches: int) -> None:
    content = _page(b"LISTED_BEFORE_THE_GAP")
    announced = _Process(7, "gap.exe", dict.fromkeys(range(0x1000, 0x1000 + (driver._ENTRY_BATCH + 1) * PAGE, PAGE), content))
    listing = announced.maps.vad_ex
    announced.maps.vad_ex = lambda offset, count: listing(offset, count) if offset < batches * driver._ENTRY_BATCH else []

    report, pages, _ = _collect(tmp_path, announced, _Process(8, "empty.exe", {}))

    assert report["unlisted"] == [{"pid": 7, "name": "gap.exe"}]
    assert report["listed"] == 1, "a process with no pages is listed"
    assert pages == content * batches
    assert report["candidates"] == batches * driver._ENTRY_BATCH


def test_bst_036_the_store_process_itself_is_not_asked_and_not_named(tmp_path: Path) -> None:
    """Its memory is the compressed blocks, and MemProcFS cannot list it on some images."""
    content = _page(b"HELD_BY_A_PROCESS")
    report, pages, _ = _collect(
        tmp_path,
        _Process(1848, "MemCompression", {}, broken_after=0, ppid=4),
        _Process(9, "MemCompression", {0x1000: content}, ppid=700),
    )

    assert (pages, report["unlisted"], report["listed"]) == (content, [], 1), "only System's own child is the store"


def test_the_driver_and_the_readers_agree_on_the_page_size() -> None:
    assert driver.STORE_PAGE_BYTES == owners_module.PAGE_BYTES == PAGE


# ---------------------------------------------------------------------------
# The owners table
# ---------------------------------------------------------------------------


def _table(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "owners.tsv"
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", newline="\n")
    return path


def test_a_table_that_agrees_with_its_pages_is_accepted_and_read_by_page(tmp_path: Path) -> None:
    lines = [_line(0, 4, 0x1000, "a"), *[_line(1, pid, 0x2000, "b") for pid in range(10, 400)], _line(2, 4, 0xFFFF_F000_0000_0000, "c d")]
    path = _table(tmp_path, *lines)

    size = check_owners(path, 3)

    assert size == path.stat().st_size
    assert list(owners_of(path, size, 0)) == [(4, 0x1000, "a")]
    assert [pid for pid, _, _ in owners_of(path, size, PAGE)] == list(range(10, 400))
    assert list(owners_of(path, size, 2 * PAGE)) == [(4, 0xFFFF_F000_0000_0000, "c d")]


@pytest.mark.parametrize(
    "lines",
    [
        [_line(0, 4, 0x1000, "a")],
        [_line(1, 4, 0x1000, "a")],
        [_line(0, 4, 0x1000, "a"), _line(1, 4, 0x1000, "a"), _line(2, 4, 0x1000, "a")],
        [_line(0, 4, 0x1000, "a"), _line(0, 4, 0x1000, "other"), _line(1, 4, 0x1000, "a")],
        [_line(1, 4, 0x1000, "a"), _line(0, 4, 0x1000, "a")],
        [_line(0, 4, 0x1001, "a"), _line(1, 4, 0x1000, "a")],
        [_line(0, 2**32, 0x1000, "a"), _line(1, 4, 0x1000, "a")],
        [_line(0, 4, 2**64, "a"), _line(1, 4, 0x1000, "a")],
        [f"{1:020d}\t4\t4096\ta"],
        ["not a line"],
    ],
    ids=["page-missing", "first-missing", "page-beyond", "twice", "order", "address-unaligned", "pid", "address", "offset-unaligned", "shape"],
)
def test_a_table_that_does_not_agree_with_two_pages_is_refused(tmp_path: Path, lines: list[str]) -> None:
    with pytest.raises(OwnersError):
        check_owners(_table(tmp_path, *lines), 2)


# ---------------------------------------------------------------------------
# BST-035: the Runner
# ---------------------------------------------------------------------------

#: Stands for the venv's Python running ``store-pages`` (and ``hibernation`` for a hibernation main image).
_STORE_DRIVER = textwrap.dedent(
    """\
    #!{python}
    import json, pathlib, sys, time

    here = pathlib.Path(__file__)
    mode = here.with_name("driver-mode").read_text()
    args = sys.argv[1:]
    with here.with_name("driver-launches").open("a") as log:
        log.write(json.dumps(args) + "\\n")
    if "hibernation" in args:
        memory = bytes(4096) + b"HIBERNATED_STRING".ljust(4096, b"\\0")
        if "--read" in args:
            sys.stdout.buffer.write(memory)
        else:
            print(len(memory))
        sys.exit(0)
    if mode == "fails":
        sys.exit("Vmm.init(): Initialization of vmm failed.")
    if mode == "slow":
        time.sleep(5)
    report = {{"pages": 2, "candidates": 5, "unread": 0, "listed": 3, "unlisted": []}}
    if mode == "none":
        report.update(pages=0, candidates=0)
    if mode == "nothing-readable":
        report.update(pages=0, unread=5)
    if mode == "no-process":
        report.update(pages=0, candidates=0, listed=0, unlisted=[{{"pid": 4, "name": "System"}}])
    if mode == "none-but-unlisted":
        report.update(pages=0, candidates=0, unlisted=[{{"pid": 9, "name": "explorer.exe"}}])
    if mode == "partial":
        report.update(unread=2, unlisted=[{{"pid": n, "name": f"p{{n}}.exe"}} for n in range(12)])
    pages = pathlib.Path(args[args.index("--pages") + 1])
    owners = pathlib.Path(args[args.index("--owners") + 1])
    count = report["pages"]
    pages.write_bytes(b"".join(text.ljust(4096, b"\\0") for text in (b"STORE_STRING_ONE", b"STORE_STRING_TWO")[:count]))
    lines = [f"{{n * 4096:020d}}\\t{{100 + n}}\\t{{8192}}\\tp.exe\\n" for n in range(count)]
    if mode == "table-short":
        lines = lines[:1]
    owners.write_text("".join(lines))
    print("a native library says something")
    print(json.dumps(report))
    """,
)


class _StoreRun(_Run):
    def __init__(self, tmp_path: Path, files: dict[str, bytes] | None = None) -> None:
        super().__init__(tmp_path, files or {"mem.raw": b"..RAW_IMAGE_STRING.."})
        self.driver = _tool(self.tools, "python", _STORE_DRIVER)

    @property
    def capability(self) -> Path:
        return self.context.output_dir / "binary_strings"

    def store_rows(self) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self.capability / "normalized.sqlite")) as conn:
            return conn.execute(
                "SELECT file, raw_file, raw_size, string_count, owners_file, owners_size FROM records WHERE offset_space = 'compressed_store'"
            ).fetchall()

    def published(self) -> list[str]:
        return sorted(path.name for path in (self.capability / "raw" / "pstrings").iterdir())

    def warned(self) -> list[str]:
        return [warning.partition(":")[0] for warning in self.context.warnings]


@posix_only
def test_bst_035_the_store_pages_become_a_row_of_the_main_image_with_its_owners_table(tmp_path: Path) -> None:
    run = _StoreRun(tmp_path)

    run.run()

    [(file, raw_file, raw_size, string_count, owners_file, owners_size)] = run.store_rows()
    assert (file, string_count) == ("mem.raw", 2)
    tsv, owners = run.capability / raw_file, run.capability / owners_file
    assert (tsv.stat().st_size, owners.stat().st_size) == (raw_size, owners_size)
    assert [line.split("\t")[0] for line in tsv.read_text().splitlines()] == [f"{0:020d}", f"{PAGE:020d}"]
    assert tsv.name.startswith("02-mem.raw.")
    assert owners.name == tsv.name.removesuffix(".tsv") + ".owners.tsv"
    assert sorted(run.context.raw_output_paths) == sorted(f"raw/pstrings/{name}" for name in run.published())
    assert len(run.published()) == 3
    assert run.context.warnings == []
    [command] = run.launches()
    assert command[2] == "store-pages"
    assert command[command.index("--") + 1 :] == ["-device", str(run.artifact / "mem.raw"), "-disable-python", "-waitinitialize"]
    assert not (run.capability / "_tmp").exists()


@posix_only
def test_bst_035_a_second_run_replaces_the_row_and_removes_the_earlier_files(tmp_path: Path) -> None:
    run = _StoreRun(tmp_path)
    run.run()
    first = run.published()

    run.run()

    assert len(run.published()) == 3
    assert not set(first) & set(run.published())
    run.mode("none")
    run.run()
    assert run.store_rows() == []
    assert [name for name in run.published() if "owners" in name] == []


@posix_only
@pytest.mark.parametrize(
    ("mode", "warnings", "rows"),
    [
        ("none", [], 0),
        ("partial", ["W_MEMORY_COMPRESSED_STORE_PARTIAL"], 1),
        ("none-but-unlisted", ["W_MEMORY_COMPRESSED_STORE_PARTIAL"], 0),
        ("nothing-readable", ["W_MEMORY_COMPRESSED_STORE_NOT_SCANNED"], 0),
        ("no-process", ["W_MEMORY_COMPRESSED_STORE_NOT_SCANNED"], 0),
        ("fails", ["W_MEMORY_COMPRESSED_STORE_NOT_SCANNED"], 0),
        ("table-short", ["W_MEMORY_COMPRESSED_STORE_NOT_SCANNED"], 0),
    ],
)
def test_bst_035_what_cannot_be_had_is_said_and_costs_only_the_store_row(tmp_path: Path, mode: str, warnings: list[str], rows: int) -> None:
    run = _StoreRun(tmp_path)
    run.mode(mode)

    run.run()

    assert run.warned() == warnings
    assert len(run.store_rows()) == rows
    assert list(run.rows()) == ["mem.raw"]
    assert len(run.published()) == 1 + 2 * rows


@posix_only
def test_bst_035_the_partial_warning_counts_the_pages_and_names_the_first_processes(tmp_path: Path) -> None:
    run = _StoreRun(tmp_path)
    run.mode("partial")

    run.run()

    [warning] = run.context.warnings
    assert "2 of 5 compressed pages could not be read" in warning
    assert "p0.exe (pid 0)" in warning
    assert "p9.exe (pid 9) and 2 more processes could not be listed" in warning
    assert "p10.exe" not in warning


@posix_only
def test_bst_035_without_memprocfs_only_the_store_is_left_out(tmp_path: Path) -> None:
    run = _StoreRun(tmp_path)
    run.context.memprocfs_path = None

    run.run()

    assert run.warned() == ["W_MEMORY_COMPRESSED_STORE_NOT_SCANNED"]
    assert "config.tools.memprocfs is not set" in run.context.warnings[0]
    assert run.store_rows() == []


@posix_only
def test_bst_035_a_hibernation_main_image_is_given_to_memprocfs_as_one(tmp_path: Path) -> None:
    run = _StoreRun(tmp_path, {"saved.dmp": HIBERFIL})

    run.run()

    [command] = [command for command in run.launches() if "store-pages" in command]
    assert command[command.index("-device") + 1] == f"hibr://file={run.artifact / 'saved.dmp'}"
    assert len(run.store_rows()) == 1


@posix_only
def test_bst_035_a_timeout_fails_the_task(tmp_path: Path) -> None:
    run = _StoreRun(tmp_path)
    run.mode("slow")
    run.context.runner_config = SimpleNamespace(pstrings=SimpleNamespace(jobs=1, timeout_seconds=1.0))  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="E_TOOL_TIMEOUT"):
        run.run()

    assert not (run.capability / "normalized.sqlite").exists()


@pytest.mark.parametrize(
    ("name", "swept"),
    [
        ("02-mem.raw.20261201T000000Z-12-0123abcd.tsv", True),
        ("02-mem.raw.20261201T000000Z-12-0123abcd.owners.tsv", True),
        ("02-mem.raw.20261201T000000Z-12-0123abcd.other.tsv", False),
    ],
)
def test_bst_035_a_cleanup_without_the_row_takes_the_owners_table_by_its_name(name: str, swept: bool) -> None:
    from atoami.core.orphan_cleanup import _PUBLISHED_TSV  # noqa: PLC0415

    assert (_PUBLISHED_TSV.fullmatch(name) is not None) is swept
