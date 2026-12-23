# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""PECmd, LECmd, JLECmd, AmcacheParser and MFTECmd's $SDS read their output as a stream (14章 MEM-001..MEM-003, MEM-005, MEM-006).

Each test starts from a large synthetic output file in the tool's own form, built from the rows recorded in
``tests/tool_output.py``, and runs what the Runner does after the tool has finished: read, convert, merge.
"""

# ruff: noqa: S101

from __future__ import annotations

import csv
import json
import pathlib
import sqlite3
import sys
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import BaseRunner, RunContext
from atoami.runners.jumplist.jlecmd import JLECmdRunner
from atoami.runners.lnk.lecmd import LECmdRunner
from atoami.runners.prefetch.pecmd import PECmdRunner
from atoami.runners.registry import amcache_catalog
from atoami.runners.registry.amcache_parser import (
    AmcacheParserChildTableRunner,
    AmcacheParserRunner,
    _Notes,
    _pattern_a_records,
    _pattern_b_records,
)
from atoami.vocabulary import ArtifactType
from tests.tool_output import amcache_device_row, amcache_driver_row, amcache_file_entry_row, jlecmd_destlist_row, lecmd_row, pecmd_path_list_row

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


#: The module whose `_parse_path` interns the path parts: `pathlib` up to Python 3.12, `pathlib._local` from 3.13.
_PATHLIB_MODULE = getattr(pathlib, "_local", pathlib)


def _context(tmp_path: Path, capability: str, artifact_type: ArtifactType) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="art-001",
        artifact_type=artifact_type,
        capability=capability,
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


class _SysWithoutIntern:
    """`sys` as pathlib sees it, with `intern` returning the string itself and everything else passed through."""

    @staticmethod
    def intern(text: str) -> str:
        return text

    def __getattr__(self, name: str) -> object:
        return getattr(sys, name)


def _peak(run: Callable[[], object], monkeypatch: pytest.MonkeyPatch) -> int:
    """The peak traced memory of `run`, leaving out the interpreter's string-intern table.

    pathlib interns every path part into one interpreter-wide table. The table only grows, doubling in a single block of
    several megabytes whenever its strings alive pass a threshold, so whether a resize lands inside a measurement depends
    on how many strings the tests before it left behind, not on the Runner. That cannot be primed away: a run of the same
    size leaves the table just under the next doubling. Interning only saves memory, so it is switched off for pathlib.
    """
    with monkeypatch.context() as patch:
        patch.setattr(_PATHLIB_MODULE, "sys", _SysWithoutIntern())
        tracemalloc.start()
        try:
            run()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()


def _count(db_path: Path, table: str = "records") -> int:
    with sqlite3.connect(db_path) as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608 -- a fixed table name


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# One case per Runner: (build the output, read + convert + merge it)
# ---------------------------------------------------------------------------


def _pecmd(tmp_path: Path, rows: int) -> Callable[[], Path]:
    output = tmp_path / "pecmd_output.json"
    with output.open("w", encoding="utf-8") as handle:
        for index in range(rows):
            handle.write(
                json.dumps(
                    pecmd_path_list_row(
                        SourceFilename=f"C:\\Windows\\Prefetch\\APP{index}.EXE-{index:08X}.pf", Hash=f"{index:08X}", ExecutableName=f"APP{index}.EXE"
                    )
                )
                + "\n"
            )
    context = _context(tmp_path, "prefetch_execution", ArtifactType.PREFETCH_DIR)

    def run() -> Path:
        runner = PECmdRunner()
        return runner._merge_and_export(context=context, incoming=runner.build_prefetch_execution_records(runner.read_pecmd_records(output), context))  # noqa: SLF001

    return run


def _lecmd(tmp_path: Path, rows: int) -> Callable[[], Path]:
    output = tmp_path / "lecmd_output.json"
    with output.open("w", encoding="utf-8") as handle:
        for index in range(rows):
            handle.write(
                json.dumps(lecmd_row(SourceFile=f"C:\\Users\\alice\\Desktop\\Link{index}.lnk", LocalPath=f"C:\\Apps\\{index}\\app.exe")) + "\n"
            )
    context = _context(tmp_path, "lnk_access", ArtifactType.LNK_DIR)

    def run() -> Path:
        runner = LECmdRunner()
        return runner._merge_and_export(context=context, incoming=runner.build_lnk_access_records(runner.read_lecmd_records(output), context))  # noqa: SLF001

    return run


def _jlecmd(tmp_path: Path, rows: int) -> Callable[[], Path]:
    output = tmp_path / "jlecmd_AutomaticDestinations.csv"
    _write_csv(
        output,
        [
            {**jlecmd_destlist_row(SourceFile=f"{index // 20:08x}.automaticDestinations-ms", EntryNumber=str(index % 20)), "Pad": "x" * 200}
            for index in range(rows)
        ],
    )
    context = _context(tmp_path, "jumplist_access", ArtifactType.JUMPLIST_DIR)

    def run() -> Path:
        runner = JLECmdRunner()
        return runner._merge_and_export(context=context, incoming=runner._iter_jumplist_records(context, ((output, "automatic"), (None, "custom"))))  # noqa: SLF001

    return run


def _amcache_raw_dir(tmp_path: Path, rows: int) -> Path:
    """A raw directory holding the CSVs AmcacheParser writes: file entries, drivers and device containers."""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    _write_csv(
        raw_dir / "acp_output_UnassociatedFileEntries.csv",
        [amcache_file_entry_row(FullPath=f"C:\\Apps\\{index}\\a.dll", SHA1=f"{index:040x}") for index in range(rows)],
    )
    _write_csv(
        raw_dir / "acp_output_DriverBinaries.csv",
        [amcache_driver_row(KeyName=f"Root\\InventoryDriverBinary\\{index}.sys", DriverName=f"{index}.sys") for index in range(rows // 4)],
    )
    _write_csv(raw_dir / "acp_output_DeviceContainers.csv", [amcache_device_row(KeyName=f"{{{index}}}") for index in range(rows // 4)])
    return raw_dir


def _amcache(tmp_path: Path, rows: int) -> Callable[[], Path]:
    raw_dir = _amcache_raw_dir(tmp_path, rows)
    context = _context(tmp_path, "amcache_file_entries", ArtifactType.AMCACHE_DIR)

    def run() -> Path:
        runner = AmcacheParserChildTableRunner()
        records = _pattern_b_records(amcache_catalog.FILE_ENTRIES, raw_dir, "Amcache.hve", _Notes())
        return runner._merge_and_export(context=context, incoming=_stamped(runner, context, records))  # noqa: SLF001

    return run


def _amcache_devices(tmp_path: Path, rows: int) -> Callable[[], Path]:
    raw_dir = _amcache_raw_dir(tmp_path, rows * 4)
    context = _context(tmp_path, "amcache_device_containers", ArtifactType.AMCACHE_DIR)

    def run() -> Path:
        runner = AmcacheParserRunner()
        records = _pattern_a_records(amcache_catalog.DEVICE_CONTAINERS, raw_dir, "Amcache.hve", _Notes())
        return runner._merge_and_export(context=context, incoming=_stamped(runner, context, records))  # noqa: SLF001

    return run


def _stamped(runner: BaseRunner, context: RunContext, records: Iterator[dict[str, object]]) -> Iterator[dict[str, object]]:
    return ({"_source": runner.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id, **record} for record in records)


#: Case -> (builder, table counted, what the peak may grow by per extra output row, in bytes; None: not at all).
#: The parent/child Runners (PECmd, LECmd, JLECmd) remember one 16-byte digest per parent and per event to count
#: repeated keys, which costs about a hundred bytes a row; the budget is a few times that and far below what
#: holding the output costs (several kilobytes a row).
_CASES: dict[str, tuple[Callable[[Path, int], Callable[[], Path]], str, int | None]] = {
    "pecmd": (_pecmd, "records", 600),
    "lecmd": (_lecmd, "records", 600),
    "jlecmd": (_jlecmd, "records", 600),
    "amcache": (_amcache, "records", 600),
    "amcache_devices": (_amcache_devices, "records", None),
}


#: The merge writes in batches of 5,000 rows, so both sizes are past one batch: below it the peak still rises with the rows.
_SMALL_OUTPUT, _LARGE_OUTPUT = 6_000, 18_000


@pytest.mark.parametrize("case", sorted(_CASES))
def test_the_peak_memory_does_not_grow_with_the_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """MEM-002: three times the output, and the peak stays (or, for the parent/child Runners, grows by a few bytes a row)."""
    build, table, budget_per_row = _CASES[case]
    peaks: dict[str, int] = {}
    rows: dict[str, int] = {}
    for name, count in (("small", _SMALL_OUTPUT), ("large", _LARGE_OUTPUT)):
        work = tmp_path / name
        (work / "out").mkdir(parents=True)
        run = build(work, count)
        outcome: list[Path] = []
        peaks[name] = _peak(lambda run=run, outcome=outcome: outcome.append(run()), monkeypatch)
        rows[name] = _count(outcome[0], table)

    assert rows["large"] > 2 * rows["small"], rows
    if budget_per_row is None:
        assert peaks["large"] < peaks["small"] * 1.5, f"the peak followed the output: {peaks}"
    else:
        growth = (peaks["large"] - peaks["small"]) / (_LARGE_OUTPUT - _SMALL_OUTPUT)
        assert growth < budget_per_row, f"the peak grew {growth:.0f} bytes per output row: {peaks}"


@pytest.mark.parametrize("case", sorted(_CASES))
def test_no_runner_reads_its_output_with_read_text_or_read_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """MEM-001: a Runner that reads the output (or a CSV) whole fails here."""
    build, _, _ = _CASES[case]
    (tmp_path / "out").mkdir()
    run = build(tmp_path, 30)
    real_text, real_bytes = Path.read_text, Path.read_bytes

    def guarded_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.parent == tmp_path and self.suffix in {".json", ".csv"}:
            pytest.fail(f"an output was read whole: {self}")
        return real_text(self, *args, **kwargs)  # type: ignore[arg-type]

    def guarded_bytes(self: Path) -> bytes:
        if self.parent == tmp_path and self.suffix in {".json", ".csv"}:
            pytest.fail(f"an output was read whole: {self}")
        return real_bytes(self)

    monkeypatch.setattr(Path, "read_text", guarded_text)
    monkeypatch.setattr(Path, "read_bytes", guarded_bytes)

    run()


# ---------------------------------------------------------------------------
# MEM-003: what the run reports is what it reported when the output was read first
# ---------------------------------------------------------------------------


def test_amcache_reports_its_undeclared_columns_after_the_merge_and_the_stores_duplicate_warning_is_not_expected(tmp_path: Path) -> None:
    """The undeclared-column count is known when the last CSV row is read, so the task adds it once the merge is done."""
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    row = {**amcache_file_entry_row(FullPath="C:\\a.dll", SHA1="1"), "NewColumn": "x"}
    _write_csv(raw_dir / "acp_output_UnassociatedFileEntries.csv", [row, row])  # identical rows: the position keeps both
    (tmp_path / "out").mkdir()
    context = _context(tmp_path, "amcache_file_entries", ArtifactType.AMCACHE_DIR)
    runner = AmcacheParserChildTableRunner()
    notes = _Notes()

    runner._merge_and_export(  # noqa: SLF001
        context=context, incoming=_stamped(runner, context, _pattern_b_records(amcache_catalog.FILE_ENTRIES, raw_dir, "Amcache.hve", notes))
    )

    assert context.warnings == []
    assert notes.warnings(capability=context.capability, source=runner.source_name) == [
        f"W_AMCACHE_UNDECLARED_COLUMN: capability=amcache_file_entries source={runner.source_name} column=NewColumn count=2"
    ]
    assert context.record_count == 4  # two rows, each with the key's last write and the link time
