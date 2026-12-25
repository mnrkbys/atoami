# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""VolatilityRunner keeps plugin output in its raw files and reads it a row at a time (14章 MEM-001, MEM-002, MEM-007).

The plugin outputs are produced by a stub that writes the rows of a large synthetic image, so what is measured is
the Runner's own handling: running the plugins, reading their output and merging the records.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import tracemalloc
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

import pytest

from atoami.runners.memory.catalog.model import load_catalog
from atoami.runners.memory.convert import convert_rows
from atoami.runners.memory.volatility import PluginOutputs, VolatilityRunner
from tests.fake_tool import patch_tool_launch
from tests.test_volatility_runner import (
    CONNECTIONS,
    NETSCAN_PLUGIN,
    PAGING_PLUGIN,
    PROCESSES,
    PSLIST_PLUGIN,
    PSLIST_ROW,
    PSSCAN_PLUGIN,
    STANDARD_TABLE,
    _context,
    _memory_dir,
    _read_records,
    _tool,
    paging_table_lines,
    typed_lines,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@pytest.fixture(autouse=True)
def _small_merge_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge holds one batch of rows, and the peak rises with the rows up to it, so both sizes below have to be past a batch.
    A batch of a tenth of the real size lets a tenth of the rows show the same thing."""
    monkeypatch.setattr("atoami.runners.base._INSERT_BATCH_SIZE", 500)


def _netscan_rows(count: int) -> Iterator[dict[str, Any]]:
    for index in range(count):
        yield {
            "Offset": 1000 + index,
            "Proto": "TCPv4",
            "LocalAddr": "10.0.0.5",
            "LocalPort": 49000 + index % 1000,
            "ForeignAddr": f"198.51.{index // 250 % 250}.{index % 250}",
            "ForeignPort": 443,
            "State": "ESTABLISHED",
            "PID": 616 + index % 40,
            "Owner": "svchost.exe",
            "Created": f"2026-08-19T01:{index % 60:02d}:20+00:00",
        }


def _install_streaming_volatility(monkeypatch: pytest.MonkeyPatch, rows_by_plugin: dict[str, Callable[[], Iterator[dict[str, Any]]]]) -> None:
    """A stub that writes each plugin's rows to the file as typed JSON Lines, generating them as it goes."""

    def fake(command: list[str], stdout: IO[bytes]) -> tuple[int, None, bytes]:
        plugin = command[-1]
        if plugin == PAGING_PLUGIN:
            stdout.write(paging_table_lines(STANDARD_TABLE))
            return 0, None, b""
        stdout.write(typed_lines(plugin, []))
        for row in rows_by_plugin.get(plugin, lambda: iter(()))():
            columns = load_catalog().declared_columns[plugin]
            stdout.write((json.dumps({"depth": 1, "values": [row.get(column.name) for column in columns]}) + "\n").encode("utf-8"))
        return 0, None, b""

    patch_tool_launch(monkeypatch, fake)


def _peak(run: Callable[[], object]) -> int:
    tracemalloc.start()
    try:
        run()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


# ---------------------------------------------------------------------------
# MEM-002: the peak does not follow the plugin output
# ---------------------------------------------------------------------------

_SMALL_OUTPUT, _LARGE_OUTPUT = 1_000, 3_000


def test_the_peak_memory_does_not_grow_with_the_plugin_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    peaks: dict[str, int] = {}
    counts: dict[str, int] = {}
    for name, rows in (("small", _SMALL_OUTPUT), ("large", _LARGE_OUTPUT)):
        work = tmp_path / name
        work.mkdir()
        context = _context(work, CONNECTIONS)
        _install_streaming_volatility(monkeypatch, {NETSCAN_PLUGIN: lambda rows=rows: _netscan_rows(rows)})
        peaks[name] = _peak(
            lambda work=work, context=context: VolatilityRunner().run(context=context, tool_path=_tool(work), artifact_path=_memory_dir(work)),
        )
        counts[name] = len(_read_records(context))

    assert counts["large"] > 2 * counts["small"], counts
    assert peaks["large"] < peaks["small"] * 1.5, f"the peak followed the plugin output: {peaks}"


def test_a_deep_tree_holds_only_a_stack_as_deep_as_the_tree() -> None:
    """MEM-007: the parent of a row is decided from a stack with one entry per level, not from the rows seen so far."""
    declared = load_catalog().declared_columns["windows.pstree.PsTree"]
    capability = load_catalog().capability(next(c.name for c in load_catalog().capabilities if "windows.pstree.PsTree" in c.plugins))

    def lines(rows: int) -> Iterator[dict[str, Any]]:
        yield {"columns": [{"name": column.name, "type": column.type} for column in declared]}
        for index in range(rows):
            yield {"depth": 1 + index % 5, "values": [index] + [None] * (len(declared) - 1)}

    def run(rows: int) -> int:
        return sum(
            1 for _ in convert_rows(plugin="windows.pstree.PsTree", lines=lines(rows), capability=capability, declared=declared, provenance={})
        )

    # The conversion holds a few KB, so one block the process allocates once in a measured window (the interned-string table growing, say, depending
    # on what ran before) is many times that. The lowest of several runs leaves it out; rows the conversion holds are held in every run.
    small, large = (min(_peak(lambda rows=rows: run(rows)) for _ in range(3)) for rows in (_SMALL_OUTPUT, _LARGE_OUTPUT))

    assert run(10) == 10
    assert large < small * 1.5, f"the conversion held rows: {small} -> {large}"


# ---------------------------------------------------------------------------
# MEM-001 / MEM-007: the rows are read when the records are built, one at a time
# ---------------------------------------------------------------------------


def test_the_lines_of_a_plugin_are_read_from_its_file_when_asked_for_and_each_time_from_the_start(tmp_path: Path) -> None:
    path = tmp_path / "plugin.jsonl"
    path.write_text("".join(json.dumps({"i": index}) + "\n" for index in range(3)), encoding="utf-8")
    outputs = PluginOutputs(paths={"p": path})

    first, second = outputs.lines_for("p"), outputs.lines_for("p")

    assert iter(first) is first
    assert [row["i"] for row in first] == [0, 1, 2]
    assert [row["i"] for row in second] == [0, 1, 2]
    assert list(outputs.lines_for("never-run")) == []


def test_the_plugin_output_is_not_read_with_read_text_or_read_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_text, real_bytes = Path.read_text, Path.read_bytes

    def guarded_text(self: Path, *args: object, **kwargs: object) -> str:
        if self.suffix == ".jsonl":
            pytest.fail(f"a plugin output was read whole: {self}")
        return real_text(self, *args, **kwargs)  # type: ignore[arg-type]

    def guarded_bytes(self: Path) -> bytes:
        if self.suffix == ".jsonl":
            pytest.fail(f"a plugin output was read whole: {self}")
        return real_bytes(self)

    monkeypatch.setattr(Path, "read_text", guarded_text)
    monkeypatch.setattr(Path, "read_bytes", guarded_bytes)
    context = _context(tmp_path, CONNECTIONS)
    _install_streaming_volatility(monkeypatch, {NETSCAN_PLUGIN: lambda: _netscan_rows(20)})

    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=_memory_dir(tmp_path))

    assert len(_read_records(context)) == 20


def test_the_records_reach_the_merge_one_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The conversion is a generator handed to the merge; nothing collects its output into a list first."""
    context = _context(tmp_path, PROCESSES)
    _install_streaming_volatility(monkeypatch, {PSLIST_PLUGIN: lambda: iter([PSLIST_ROW] * 3), PSSCAN_PLUGIN: lambda: iter([PSLIST_ROW])})
    seen: list[object] = []
    real_merge = VolatilityRunner._merge_and_export  # noqa: SLF001

    def spy(self: VolatilityRunner, *, context: object, incoming: object) -> Path:
        seen.append(incoming)
        return real_merge(self, context=context, incoming=incoming)  # type: ignore[arg-type]

    monkeypatch.setattr(VolatilityRunner, "_merge_and_export", spy)

    VolatilityRunner().run(context=context, tool_path=_tool(tmp_path), artifact_path=_memory_dir(tmp_path))

    [incoming] = seen
    assert iter(incoming) is incoming  # type: ignore[call-overload]
    assert len(_read_records(context)) == 4
