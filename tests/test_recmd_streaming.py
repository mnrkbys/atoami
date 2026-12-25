# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""RECmd reads its output, and the plugin detail files its rows point at, as streams (14章 MEM-001..MEM-003, MEM-005, MEM-006).

The mapping of a ``(plugin)`` row to a line of its plugin file is pinned by the existing cases in
``test_recmd_runner.py``; these check that it holds when the lines are read one at a time, that the files are not
read whole, and that the memory does not follow the length of the output or of the plugin files.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import sqlite3
import tracemalloc
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.runners.base import RunContext
from atoami.runners.registry.recmd import BatchRun, RECmdRunner, _PluginLineReader
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture(autouse=True)
def _small_merge_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge holds one batch of rows, and the peak rises with the rows up to it, so both sizes below have to be past a batch.
    A batch of a tenth of the real size lets a tenth of the rows show the same thing."""
    monkeypatch.setattr("atoami.runners.base._INSERT_BATCH_SIZE", 500)


def _context(tmp_path: Path) -> RunContext:
    return RunContext(
        host_id="host-1",
        artifact_id="art-001",
        artifact_type=ArtifactType.REGISTRY_DIR,
        capability="registry_entries",
        output_dir=tmp_path / "out",
        export_normalized_json=False,
    )


def _row(index: int, **overrides: object) -> dict[str, object]:
    return {
        "HivePath": "C:\\Evidence\\NTUSER.DAT",
        "HiveType": "NTUSER",
        "Category": "Autoruns",
        "Description": "Run",
        "KeyPath": f"ROOT\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\{index}",
        "ValueName": f"v{index}",
        "ValueType": "RegSz",
        "ValueData": "C:\\Program Files\\App\\app.exe " + "x" * 200,
        "LastWriteTimestamp": "2026-05-01T12:00:00.0000000+00:00",
        **overrides,
    }


def _run(tmp_path: Path, output: Path, *, runs: list[BatchRun] | None = None) -> tuple[RunContext, Path]:
    (tmp_path / "out").mkdir(exist_ok=True)
    context = _context(tmp_path)
    runner = RECmdRunner()
    batches = runs or [BatchRun(batch="DFIRBatch.reb", output_path=output, log_path=tmp_path / "log.log")]
    events = runner._iter_batch_events(batches, {}, context, tmp_path)  # noqa: SLF001
    normalized = runner._merge_and_export(context=context, incoming=runner.build_registry_entries_records(events, context))  # noqa: SLF001
    return context, normalized


def _records(db_path: Path) -> list[dict[str, object]]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM registry_items ORDER BY rowid")]


def _peak(run: Callable[[], object]) -> int:
    tracemalloc.start()
    try:
        run()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


# ---------------------------------------------------------------------------
# MEM-002: the memory follows neither the output nor the plugin detail files
# ---------------------------------------------------------------------------

_SMALL_OUTPUT, _LARGE_OUTPUT = 1_000, 3_000
#: ``registry_entries`` is pattern B: the merge keeps one 16-byte digest per parent row and per child row to count repeated keys, so the peak may
#: grow by a few hundred bytes for each row more, and no more (docs/design/14-quality-and-ops.md MEM-002). Holding the output would grow it by its size.
_BYTES_PER_ADDED_ROW = 300


_MEASUREMENTS = 3


def _write_plain(work: Path, rows: int) -> Path:
    output = work / "recmd_output.json"
    output.write_text("".join(json.dumps(_row(index)) + "\n" for index in range(rows)), encoding="utf-8")
    return output


def _write_plugin(work: Path, rows: int) -> Path:
    plugin = work / "plugin.json"
    plugin.write_text("".join(json.dumps({"Detail": f"d{index}", "Pad": "p" * 200}) + "\n" for index in range(rows)), encoding="utf-8")
    output = work / "recmd_output.json"
    output.write_text(
        "".join(json.dumps(_row(index, ValueType="(plugin)", PluginDetailFile=str(plugin))) + "\n" for index in range(rows)), encoding="utf-8"
    )
    return output


def _stored(db_path: Path) -> tuple[int, int, int]:
    """The parent rows, the child (time) rows, and the parents whose ``details`` hold the plugin line's ``Detail`` that a run stored."""
    with sqlite3.connect(db_path) as conn:
        parents = conn.execute("SELECT COUNT(*) FROM registry_items").fetchone()[0]
        children = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        with_plugin = conn.execute("SELECT COUNT(*) FROM registry_items WHERE json_extract(details, '$.Detail') IS NOT NULL").fetchone()[0]
    return parents, children, with_plugin


def _lowest_peak(tmp_path: Path, name: str, rows: int, write: Callable[[Path, int], Path], *, plugin: bool = False) -> int:
    """The lowest traced peak of :data:`_MEASUREMENTS` runs over ``rows`` rows, each in a fresh directory.

    A one-off block (the interned-string table growing) can land in a measured window, depending on what ran before in the process; the lowest of
    several runs leaves it out. Every run must store what it was given, which is checked after the measurement: ``rows`` parents, one time child
    each, and, for plugin rows, the plugin line's own ``Detail`` in each parent's ``details``. A run that dropped rows or never read the plugin
    file has a low peak for the wrong reason.
    """
    peaks: list[int] = []
    for attempt in range(_MEASUREMENTS):
        work = tmp_path / f"{name}-{attempt}"
        work.mkdir()
        output = write(work, rows)
        outcome: list[Path] = []
        peak = _peak(lambda work=work, output=output, outcome=outcome: outcome.append(_run(work, output)[1]))
        assert _stored(outcome[0]) == (rows, rows, rows if plugin else 0), f"run {attempt} of {name} did not store the rows it was given"
        peaks.append(peak)
    return min(peaks)


def _assert_flat(tmp_path: Path, write: Callable[[Path, int], Path], what: str, *, plugin: bool = False) -> None:
    # A run of the large size first, untraced, so that what the first run of a size builds once is built before anything is measured.
    (tmp_path / "warm").mkdir()
    _run(tmp_path / "warm", write(tmp_path / "warm", _LARGE_OUTPUT))
    peaks = {name: _lowest_peak(tmp_path, name, rows, write, plugin=plugin) for name, rows in (("small", _SMALL_OUTPUT), ("large", _LARGE_OUTPUT))}

    assert peaks["large"] - peaks["small"] < (_LARGE_OUTPUT - _SMALL_OUTPUT) * _BYTES_PER_ADDED_ROW, f"the peak followed the {what}: {peaks}"


def test_the_peak_memory_does_not_grow_with_the_output(tmp_path: Path) -> None:
    _assert_flat(tmp_path, _write_plain, "output")


def test_the_peak_memory_does_not_grow_with_the_length_of_a_plugin_detail_file(tmp_path: Path) -> None:
    """The lines of every plugin file used to be kept for the whole run."""
    _assert_flat(tmp_path, _write_plugin, "plugin file", plugin=True)


def test_a_run_that_never_read_the_plugin_file_is_not_measured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_PluginLineReader, "next_line", lambda _self: None)

    with pytest.raises(AssertionError, match="run 0 of unread did not store"):
        _lowest_peak(tmp_path, "unread", 100, _write_plugin, plugin=True)


def test_a_run_that_dropped_rows_is_not_measured(tmp_path: Path) -> None:
    """The lowest peak is only taken from runs that stored what they were given: a run that lost rows would pass for the wrong reason."""
    with pytest.raises(AssertionError, match="run 0 of lost did not store"):
        _lowest_peak(tmp_path, "lost", 100, lambda work, rows: _write_plain(work, rows - 1))


# ---------------------------------------------------------------------------
# MEM-001: nothing is read whole
# ---------------------------------------------------------------------------


def test_neither_the_output_nor_a_plugin_detail_file_is_read_with_read_text_or_read_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = tmp_path / "plugin.json"
    plugin.write_text("".join(json.dumps({"Detail": index}) + "\n" for index in range(5)), encoding="utf-8")
    output = tmp_path / "recmd_output.json"
    output.write_text(
        "".join(json.dumps(_row(index, ValueType="(plugin)", PluginDetailFile=str(plugin))) + "\n" for index in range(5)), encoding="utf-8"
    )
    real_text, real_bytes = Path.read_text, Path.read_bytes

    def guarded_text(self: Path, *args: object, **kwargs: object) -> str:
        if self in {plugin, output}:
            pytest.fail(f"read whole: {self}")
        return real_text(self, *args, **kwargs)  # type: ignore[arg-type]

    def guarded_bytes(self: Path) -> bytes:
        if self in {plugin, output}:
            pytest.fail(f"read whole: {self}")
        return real_bytes(self)

    monkeypatch.setattr(Path, "read_text", guarded_text)
    monkeypatch.setattr(Path, "read_bytes", guarded_bytes)

    _, normalized = _run(tmp_path, output)

    assert [json.loads(str(record["details"]))["Detail"] for record in _records(normalized)] == [0, 1, 2, 3, 4]


# ---------------------------------------------------------------------------
# MEM-006: the plugin detail file reader
# ---------------------------------------------------------------------------


def test_the_reader_gives_the_non_blank_lines_in_order_stripped_and_then_none(tmp_path: Path) -> None:
    path = tmp_path / "plugin.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'  {"a": 1}  \r\n\r\n\n{"b": 2}\n   \n{"c": 3}')
    reader = _PluginLineReader(path)

    assert [reader.next_line() for _ in range(5)] == ['{"a": 1}', '{"b": 2}', '{"c": 3}', None, None]


def test_a_missing_plugin_file_gives_no_lines_and_the_rows_use_value_data(tmp_path: Path) -> None:
    assert _PluginLineReader(tmp_path / "missing.json").next_line() is None
    output = tmp_path / "recmd_output.json"
    output.write_text(json.dumps(_row(1, ValueType="(plugin)", PluginDetailFile=str(tmp_path / "missing.json"))) + "\n", encoding="utf-8")

    _, normalized = _run(tmp_path, output)

    [record] = _records(normalized)
    assert record["value_type"] == "(plugin)"
    assert "ValueData" in json.loads(str(record["details"]))


def test_a_plugin_file_that_stops_being_readable_part_way_gives_its_lines_so_far_then_value_data(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin.json"
    plugin.write_bytes(b'{"Detail": 0}\n{"Detail": 1}\n\xff\xfe broken\n{"Detail": 3}\n')
    output = tmp_path / "recmd_output.json"
    output.write_text(
        "".join(json.dumps(_row(index, ValueType="(plugin)", PluginDetailFile=str(plugin))) + "\n" for index in range(4)), encoding="utf-8"
    )

    _, normalized = _run(tmp_path, output)

    details = [json.loads(str(record["details"])) for record in _records(normalized)]
    assert [detail.get("Detail") for detail in details] == [0, 1, None, None]
    assert all("ValueData" in detail for detail in details[2:]), "the rows after the break fall back to ValueData"


def test_a_line_that_is_not_an_object_is_taken_by_its_row_which_falls_back_to_value_data(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin.json"
    plugin.write_text('{"Detail": 0}\n[1, 2]\nnot json\n{"Detail": 3}\n', encoding="utf-8")
    output = tmp_path / "recmd_output.json"
    output.write_text(
        "".join(json.dumps(_row(index, ValueType="(plugin)", PluginDetailFile=str(plugin))) + "\n" for index in range(4)), encoding="utf-8"
    )

    _, normalized = _run(tmp_path, output)

    details = [json.loads(str(record["details"])) for record in _records(normalized)]
    assert [detail.get("Detail") for detail in details] == [0, None, None, 3]


def test_one_open_file_per_plugin_file_in_use_and_all_closed_when_the_run_is_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugins = []
    for number in range(3):
        plugin = tmp_path / f"plugin{number}.json"
        plugin.write_text("".join(json.dumps({"n": number, "i": index}) + "\n" for index in range(50)), encoding="utf-8")
        plugins.append(plugin)
    output = tmp_path / "recmd_output.json"
    output.write_text(
        "".join(
            json.dumps(_row(index, ValueType="(plugin)", PluginDetailFile=str(plugins[index % 3]), KeyPath=f"k{index}")) + "\n"
            for index in range(150)
        ),
        encoding="utf-8",
    )
    opened: list[_PluginLineReader] = []
    real_init = _PluginLineReader.__init__

    def tracking_init(self: _PluginLineReader, path: Path) -> None:
        real_init(self, path)
        opened.append(self)

    monkeypatch.setattr(_PluginLineReader, "__init__", tracking_init)

    _run(tmp_path, output)

    assert len(opened) == 3
    assert all(reader._handle is None and reader._finished for reader in opened), "a plugin file was left open"  # noqa: SLF001


def test_a_run_that_fails_part_way_closes_the_plugin_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = tmp_path / "plugin.json"
    plugin.write_text("".join(json.dumps({"i": index}) + "\n" for index in range(10)), encoding="utf-8")
    output = tmp_path / "recmd_output.json"
    output.write_text(
        "".join(json.dumps(_row(index, ValueType="(plugin)", PluginDetailFile=str(plugin))) + "\n" for index in range(3)), encoding="utf-8"
    )
    opened: list[_PluginLineReader] = []
    real_init = _PluginLineReader.__init__

    def tracking_init(self: _PluginLineReader, path: Path) -> None:
        real_init(self, path)
        opened.append(self)

    monkeypatch.setattr(_PluginLineReader, "__init__", tracking_init)
    real_build = RECmdRunner._enrich_details  # noqa: SLF001
    calls = []

    def failing_third(self: RECmdRunner, details: dict[str, object], event: dict[str, object]) -> str:
        calls.append(1)
        if len(calls) == 3:
            msg = "the third row cannot be converted"
            raise ValueError(msg)
        return real_build(self, details, event)

    monkeypatch.setattr(RECmdRunner, "_enrich_details", failing_third)

    with pytest.raises(ValueError, match="third row"):
        _run(tmp_path, output)

    assert opened
    assert all(reader._handle is None for reader in opened), "a plugin file was left open after the failure"  # noqa: SLF001


# ---------------------------------------------------------------------------
# MEM-003: the warnings and their order
# ---------------------------------------------------------------------------


def test_the_warnings_come_in_batch_order_then_those_the_rows_earn(tmp_path: Path) -> None:
    """A batch that wrote nothing, a batch's lines that were not JSON, then what the rows add up to."""
    first, third = tmp_path / "first.json", tmp_path / "third.json"
    first.write_text(json.dumps(_row(1)) + "\nnoise\n" + json.dumps(_row(2, LastWriteTimestamp="")) + "\n", encoding="utf-8")
    third.write_text(json.dumps(_row(3)) + "\n", encoding="utf-8")
    runs = [
        BatchRun(batch="One.reb", output_path=first, log_path=tmp_path / "1.log"),
        BatchRun(batch="Two.reb", output_path=None, log_path=tmp_path / "2.log"),
        BatchRun(batch="Three.reb", output_path=third, log_path=tmp_path / "3.log"),
    ]

    context, normalized = _run(tmp_path, first, runs=runs)

    kinds = [warning.split(":", 1)[0] for warning in context.warnings]
    assert kinds == ["W_RECMD_INVALID_JSON_LINE", "W_RECMD_BATCH_NO_RESULTS", "W_RECMD_TIMESTAMP_UNPARSED"]
    assert "name=One.reb count=1 first_line=2" in context.warnings[0]
    assert len(_records(normalized)) == 3  # the rows
    assert context.record_count == 2  # the times they carry: the row without a readable time has none
