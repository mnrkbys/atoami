# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The streaming readers shared by the Runners (14章 MEM-001, MEM-002, MEM-005).

They have to give what reading the whole output gave, while holding one object (or one array
element, or one CSV row) at a time.
"""

# ruff: noqa: S101

from __future__ import annotations

import csv
import io
import json
import sqlite3
import tracemalloc
from pathlib import Path

import pytest

from atoami.runners import common
from atoami.runners.common import iter_csv_rows, iter_json_objects_from_file, iter_json_objects_in


def _read(text: str, *, tolerant: bool = False) -> tuple[list[dict[str, object]], list[int] | None]:
    invalid: list[int] | None = [] if tolerant else None
    return list(iter_json_objects_in(io.StringIO(text), invalid_lines=invalid)), invalid


# ---------------------------------------------------------------------------
# MEM-005: JSON Lines and arrays, read the way the whole text was
# ---------------------------------------------------------------------------


def test_json_lines_blank_lines_and_non_objects() -> None:
    objects, _ = _read('{"a":1}\n\n   \n{"b":2}\n[1,2]\n3\n{"c":3}\n', tolerant=True)
    assert objects == [{"a": 1}, {"b": 2}, {"c": 3}]


@pytest.mark.parametrize(
    "text",
    [
        '[{"a":1},{"b":2},{"c":[1,2]}]',  # one line
        '[\n  {"a": 1},\n  {"b": 2},\n  {"c": [1, 2]}\n]\n',  # one element per line
        '\n\n  [ {"a":1} , {"b":2}\n,{"c":[1,2]} ]  \n',  # whitespace everywhere
    ],
    ids=["one-line", "per-line", "loose"],
)
def test_an_array_is_read_element_by_element(text: str) -> None:
    objects, _ = _read(text)
    assert objects == [{"a": 1}, {"b": 2}, {"c": [1, 2]}]


def test_non_object_array_elements_are_dropped() -> None:
    assert _read('[{"a":1}, 3, "x", null, [1], {"b":2}]')[0] == [{"a": 1}, {"b": 2}]


def test_an_array_larger_than_the_read_chunk_is_read_whole_and_in_order() -> None:
    elements = [{"i": index, "pad": "x" * 200} for index in range(2000)]  # about 450 KB on one line
    objects, _ = _read(json.dumps(elements))
    assert objects == elements


def test_an_element_that_straddles_a_chunk_boundary_is_decoded_whole() -> None:
    big = {"k": "y" * 100_000}  # longer than one chunk
    objects, _ = _read(json.dumps([big, {"after": 1}]))
    assert objects == [big, {"after": 1}]


def test_a_single_object_on_several_lines_is_one_object() -> None:
    assert _read('{\n  "a": 1,\n  "b": [1, 2]\n}\n')[0] == [{"a": 1, "b": [1, 2]}]


def test_empty_and_blank_output_is_no_objects() -> None:
    assert _read("")[0] == []
    assert _read("  \n\n")[0] == []


def test_an_array_that_ends_early_raises_as_parsing_the_whole_text_did() -> None:
    with pytest.raises(json.JSONDecodeError):
        _read('[{"a":1},')


def test_a_line_that_is_not_json_raises_unless_the_caller_collects_them() -> None:
    with pytest.raises(json.JSONDecodeError):
        _read('{"a":1}\nnot json\n')


def test_lines_that_are_not_json_are_numbered_against_the_file() -> None:
    """Line numbers match what an operator opens: blank lines and a leading blank count."""
    objects, invalid = _read('\n{"a":1}\ndiagnostic\n\n{"b":2}\nanother\n', tolerant=True)
    assert objects == [{"a": 1}, {"b": 2}]
    assert invalid == [3, 6]


def test_the_bom_of_a_file_is_not_a_bad_first_line(tmp_path: Path) -> None:
    path = tmp_path / "out.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'{"a":1}\nnoise\n{"b":2}\n')
    invalid: list[int] = []
    assert list(iter_json_objects_from_file(path, invalid_lines=invalid)) == [{"a": 1}, {"b": 2}]
    assert invalid == [2]


def test_the_file_reader_gives_the_same_objects_as_the_stream_reader(tmp_path: Path) -> None:
    text = "".join(json.dumps({"i": index}) + "\n" for index in range(50))
    path = tmp_path / "out.jsonl"
    path.write_text(text, encoding="utf-8")
    assert list(iter_json_objects_from_file(path)) == _read(text)[0]


# ---------------------------------------------------------------------------
# MEM-001 / MEM-002: not read whole, memory does not follow the size
# ---------------------------------------------------------------------------


def _write_jsonl(path: Path, count: int) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for index in range(count):
            handle.write(json.dumps({"i": index, "text": "a" * 400, "nested": {"k": ["v"] * 20}}) + "\n")


def _write_array(path: Path, count: int) -> None:
    with path.open("w", encoding="utf-8") as handle:
        handle.write("[\n")
        for index in range(count):
            handle.write(("," if index else "") + json.dumps({"i": index, "text": "a" * 400, "nested": {"k": ["v"] * 20}}) + "\n")
        handle.write("]\n")


def _peak_while_consuming(path: Path) -> tuple[int, int]:
    """(objects read, the Python allocation peak while reading them one at a time and dropping each)."""
    tracemalloc.start()
    try:
        count = sum(1 for _ in iter_json_objects_from_file(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return count, peak


@pytest.mark.parametrize("writer", [_write_jsonl, _write_array], ids=["jsonl", "array"])
def test_the_peak_memory_does_not_grow_with_the_size_of_the_output(tmp_path: Path, writer: object) -> None:
    """MEM-002: doubling the input leaves the peak where it was (an implementation that holds the output more than doubles it)."""
    small, large = tmp_path / "small", tmp_path / "large"
    writer(small, 5_000)  # type: ignore[operator]
    writer(large, 20_000)  # type: ignore[operator]

    small_count, small_peak = _peak_while_consuming(small)
    large_count, large_peak = _peak_while_consuming(large)

    assert (small_count, large_count) == (5_000, 20_000)
    assert large_peak < small_peak * 2, f"peak grew with the input: {small_peak} -> {large_peak}"
    assert large_peak < large.stat().st_size / 8, "the peak is a fraction of the output, so it was not held whole"


def test_the_output_is_not_read_through_read_text_or_read_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """MEM-001: a reader that calls ``Path.read_text`` / ``read_bytes`` fails here."""
    path = tmp_path / "out.jsonl"
    _write_jsonl(path, 10)

    def refuse(*_args: object, **_kwargs: object) -> str:
        pytest.fail("the output was read whole")

    monkeypatch.setattr(Path, "read_text", refuse)
    monkeypatch.setattr(Path, "read_bytes", refuse)

    assert len(list(iter_json_objects_from_file(path))) == 10


def test_the_reader_is_lazy_it_reads_a_line_only_when_asked_for_the_next_object() -> None:
    class Counting(io.StringIO):
        reads = 0

        def readline(self, *args: object, **kwargs: object) -> str:
            type(self).reads += 1
            return super().readline(*args, **kwargs)

    Counting.reads = 0
    iterator = iter_json_objects_in(Counting("".join(json.dumps({"i": index}) + "\n" for index in range(100))))
    next(iterator)
    next(iterator)

    assert Counting.reads <= 3


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def test_the_csv_rows_come_out_as_the_whole_text_gave_them(tmp_path: Path) -> None:
    path = tmp_path / "out.csv"
    path.write_bytes('﻿Name,Value,Note\r\nA,1,"line one\r\nline two"\r\nB,2,\r\n\r\nC,3,é\r\n'.encode())

    # What the whole-text reader gave: read_text, then DictReader over it.
    assert list(iter_csv_rows(path)) == [dict(row) for row in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))]
    assert next(iter(iter_csv_rows(path))) == {"Name": "A", "Value": "1", "Note": "line one\nline two"}


def test_the_csv_is_not_read_through_read_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "out.csv"
    path.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_k: pytest.fail("the CSV was read whole"))

    assert list(iter_csv_rows(path)) == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]


def test_the_csv_peak_memory_does_not_grow_with_the_size(tmp_path: Path) -> None:
    def write(path: Path, rows: int) -> None:
        with path.open("w", encoding="utf-8") as handle:
            handle.write("A,B,C\n")
            for index in range(rows):
                handle.write(f"{index},{'x' * 300},{'y' * 100}\n")

    def peak(path: Path) -> int:
        tracemalloc.start()
        try:
            for _ in iter_csv_rows(path):
                pass
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    small, large = tmp_path / "small.csv", tmp_path / "large.csv"
    write(small, 5_000)
    write(large, 20_000)

    assert peak(large) < peak(small) * 2


# ---------------------------------------------------------------------------
# Output that is not plain JSON Lines (what Hayabusa's JSON output looks like)
# ---------------------------------------------------------------------------


def test_several_objects_written_one_after_another_on_a_line_are_cut_apart() -> None:
    assert _read('{"a":1}{"b":2} {"c":3}\n{"d":4}\n')[0] == [{"a": 1}, {"b": 2}, {"c": 3}, {"d": 4}]


def test_pretty_printed_objects_one_after_another_are_each_one_object() -> None:
    """``-J`` writes each record spread over lines, one record after another."""
    text = '{\n  "a": 1,\n  "n": {"x": [1, 2]}\n}\n{\n  "b": 2\n}\n'
    assert _read(text)[0] == [{"a": 1, "n": {"x": [1, 2]}}, {"b": 2}]


def test_the_lines_a_pretty_printed_object_took_do_not_shift_the_numbers_of_later_bad_lines() -> None:
    objects, invalid = _read('{"a":1}\nnoise\n{"b":2}\n', tolerant=True)
    assert (objects, invalid) == ([{"a": 1}, {"b": 2}], [2])


def test_garbage_after_an_object_on_a_line_is_an_error() -> None:
    with pytest.raises(json.JSONDecodeError):
        _read('{"a":1} trailing words\n')


def test_a_value_that_is_not_an_object_is_dropped_or_refused_as_asked() -> None:
    text = '{"a":1}\n[1,2]\n3\n{"b":2}\n'
    assert _read(text, tolerant=True)[0] == [{"a": 1}, {"b": 2}]
    with pytest.raises(TypeError, match="JSON objects only"):
        list(iter_json_objects_in(io.StringIO(text), objects_only=True))


def test_an_array_after_the_first_line_is_not_an_array_of_the_output() -> None:
    """Only the first line with anything on it makes the output an array."""
    assert _read('{"a":1}\n[{"b":2}]\n', tolerant=True)[0] == [{"a": 1}]


def test_output_that_goes_on_after_an_array_is_read_line_by_line_with_true_line_numbers() -> None:
    """Old behaviour: a document that is not one array is lines (``[1]`` is one line, and a non-object)."""
    objects, invalid = _read('[1]\n{"a": 1}\nnoise\n["x"]\n{"b": 2}\nmore noise\n', tolerant=True)
    assert objects == [{"a": 1}, {"b": 2}]
    assert invalid == [3, 6]


def test_the_line_numbers_after_a_multiline_array_count_the_lines_it_took() -> None:
    objects, invalid = _read('[\n  {"a": 1},\n  {"b": 2}\n]\nnoise\n{"c": 3}\n', tolerant=True)
    assert objects == [{"a": 1}, {"b": 2}, {"c": 3}]
    assert invalid == [5]


def test_the_rest_of_the_line_a_one_line_array_ends_on_is_read() -> None:
    objects, invalid = _read('[{"a": 1}] noise\n{"b": 2}\n', tolerant=True)
    assert objects == [{"a": 1}, {"b": 2}]
    assert invalid == [1]


# ---------------------------------------------------------------------------
# F-0005 (what is held, whatever the lines look like): one line, many values; one huge garbage line
# ---------------------------------------------------------------------------

_OBJECT_PAD = "p" * 500


def _compact_array(path: Path, count: int, *, separator: str = ",") -> None:
    path.write_text("[" + separator.join(json.dumps({"i": index, "pad": _OBJECT_PAD}) for index in range(count)) + "]", encoding="utf-8")


def _concatenated_on_one_line(path: Path, count: int) -> None:
    path.write_text("".join(json.dumps({"i": index, "pad": _OBJECT_PAD}) for index in range(count)) + "\n", encoding="utf-8")


def _peak_of_reading(path: Path, **kwargs: object) -> tuple[int, int]:
    tracemalloc.start()
    try:
        count = sum(1 for _ in iter_json_objects_from_file(path, **kwargs))  # type: ignore[arg-type]
        return count, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("write", [_compact_array, _concatenated_on_one_line], ids=["compact-array", "objects-on-one-line"])
def test_a_whole_output_on_one_line_is_not_held_and_the_peak_does_not_grow_with_it(tmp_path: Path, write: object) -> None:
    """The first line used to be read whole (and kept) before any element was handed out."""
    small, large = tmp_path / "small", tmp_path / "large"
    write(small, 5_000)  # type: ignore[operator]
    write(large, 20_000)  # type: ignore[operator]

    small_count, small_peak = _peak_of_reading(small)
    large_count, large_peak = _peak_of_reading(large)

    assert (small_count, large_count) == (5_000, 20_000)
    assert large.stat().st_size > 3 * small.stat().st_size
    assert large_peak < small_peak * 1.5, f"the peak followed the output: {small_peak} -> {large_peak}"
    assert large_peak < large.stat().st_size / 10


def test_a_huge_line_of_text_that_is_not_json_is_skipped_without_being_held(tmp_path: Path) -> None:
    path = tmp_path / "out.json"
    path.write_text('{"a": 1}\n' + "x" * 5_000_000 + '\n{"b": 2}\n', encoding="utf-8")
    invalid: list[int] = []

    tracemalloc.start()
    try:
        objects = list(iter_json_objects_from_file(path, invalid_lines=invalid))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert objects == [{"a": 1}, {"b": 2}]
    assert invalid == [2]
    assert peak < 1_000_000, f"the garbage line was held: {peak}"


# ---------------------------------------------------------------------------
# F-0062: a valid object that spans lines is evidence even when bad lines are collected
# ---------------------------------------------------------------------------

_PRETTY = json.dumps({"HivePath": "C:\\H", "KeyPath": "ROOT\\k", "ValueName": "v", "Nested": {"a": [1, 2]}}, indent=2)


def test_a_valid_object_over_several_lines_is_one_object_when_bad_lines_are_collected() -> None:
    objects, invalid = _read(_PRETTY + "\n", tolerant=True)

    assert objects == [json.loads(_PRETTY)]
    assert invalid == []


def test_a_valid_multiline_object_amid_diagnostics_keeps_the_true_positions_of_the_bad_lines(tmp_path: Path) -> None:
    path = tmp_path / "out.json"
    lines = ["Warning: dirty hive", *_PRETTY.splitlines(), "also not json", '{"after": 1}', "trailing words"]
    path.write_bytes(b"\xef\xbb\xbf" + "\n".join(lines).encode("utf-8"))
    invalid: list[int] = []

    objects = list(iter_json_objects_from_file(path, invalid_lines=invalid))

    assert objects == [json.loads(_PRETTY), {"after": 1}]
    first_object_line_count = len(_PRETTY.splitlines())
    assert invalid == [1, 1 + first_object_line_count + 1, 1 + first_object_line_count + 3]


def test_a_broken_record_costs_only_its_own_lines_and_the_good_rows_after_it_are_kept() -> None:
    text = '{"a": 1\n{"b": 2}\n{"c": 3}\n'
    objects, invalid = _read(text, tolerant=True)

    assert objects == [{"b": 2}, {"c": 3}]
    assert invalid == [1]


def test_a_broken_multiline_record_is_its_fragments_not_the_rows_after_it() -> None:
    text = '{\n  "a": 1,\n  "b": [\n}\n{"good": true}\n'
    objects, invalid = _read(text, tolerant=True)

    assert objects == [{"good": True}]
    assert invalid == [1, 2, 3, 4]


def test_a_pretty_object_is_one_object_whatever_the_read_size(monkeypatch: pytest.MonkeyPatch) -> None:
    for size in (1, 2, 3, 5, 8, 13, 64):
        monkeypatch.setattr(common, "_READ_CHARS", size)
        objects, invalid = _read("diag\n" + _PRETTY + "\n" + _PRETTY + "\nend\n", tolerant=True)
        assert objects == [json.loads(_PRETTY)] * 2, size
        assert invalid == [1, len(_PRETTY.splitlines()) * 2 + 2], size


def test_recmd_keeps_the_stored_row_when_the_same_row_arrives_formatted_over_several_lines(tmp_path: Path) -> None:
    """The merge replaces the Runner's rows: a valid row in the other layout must come back as one row, not none."""
    from tests.test_recmd_streaming import _row, _run  # noqa: PLC0415

    first = tmp_path / "first"
    first.mkdir()
    output = first / "recmd_output.json"
    row = _row(1)
    output.write_text(json.dumps(row) + "\n", encoding="utf-8")
    _, normalized = _run(first, output)
    with sqlite3.connect(normalized) as conn:
        stored = conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    assert stored == 1

    output.write_text(json.dumps(row, indent=2) + "\n", encoding="utf-8")
    context, normalized = _run(first, output)

    with sqlite3.connect(normalized) as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    assert context.record_count == 1
    assert not [warning for warning in context.warnings if "INVALID_JSON_LINE" in warning]


# ---------------------------------------------------------------------------
# F-0063: the separators of an array are the JSON grammar's
# ---------------------------------------------------------------------------

_BAD_ARRAYS = {
    "missing-comma": '[{"a":1} {"b":2}]',
    "trailing-comma": '[{"a":1},]',
    "leading-comma": '[, {"a":1}]',
    "repeated-comma": '[{"a":1},, {"b":2}]',
    "only-a-comma": "[,]",
    "comma-before-end-after-space": '[{"a":1} , ]',
    "unterminated": '[{"a":1},',
    "no-closing-bracket": '[{"a":1}',
}


@pytest.mark.parametrize("text", list(_BAD_ARRAYS.values()), ids=list(_BAD_ARRAYS))
@pytest.mark.parametrize("read_size", [1, 3, 7, 4096])
def test_an_array_that_breaks_the_separator_grammar_is_an_error(monkeypatch: pytest.MonkeyPatch, text: str, read_size: int) -> None:
    monkeypatch.setattr(common, "_READ_CHARS", read_size)
    with pytest.raises(json.JSONDecodeError):
        _read(text)


@pytest.mark.parametrize("text", list(_BAD_ARRAYS.values()), ids=list(_BAD_ARRAYS))
@pytest.mark.parametrize("pad", [0, 1, 2, 5, 11])
def test_the_same_arrays_at_any_alignment_with_the_reads(monkeypatch: pytest.MonkeyPatch, text: str, pad: int) -> None:
    """The error does not depend on where a read ends: shift the text against reads of 4 characters."""
    monkeypatch.setattr(common, "_READ_CHARS", 4)
    with pytest.raises(json.JSONDecodeError):
        _read(" " * pad + text)


@pytest.mark.parametrize("read_size", [1, 3, 7, 4096])
def test_a_bad_array_costs_one_line_when_bad_lines_are_collected(monkeypatch: pytest.MonkeyPatch, read_size: int) -> None:
    monkeypatch.setattr(common, "_READ_CHARS", read_size)
    objects, invalid = _read('[{"a":1} {"b":2}]\n{"c":3}\n', tolerant=True)

    assert objects == [{"a": 1}, {"c": 3}]
    assert invalid == [1]


@pytest.mark.parametrize("read_size", [1, 2, 3, 5, 8, 4096])
@pytest.mark.parametrize("pad", [0, 1, 3, 6])
def test_valid_arrays_are_read_the_same_at_every_alignment_of_the_reads(monkeypatch: pytest.MonkeyPatch, read_size: int, pad: int) -> None:
    monkeypatch.setattr(common, "_READ_CHARS", read_size)
    text = " " * pad + '[ {"a": 1} ,\n{"b": [1, 2, {"c": "x,y]"}]} , 3 , "s" ,{"d": 4.5e3}\n]\n{"e": 5}\n'

    assert _read(text)[0] == [{"a": 1}, {"b": [1, 2, {"c": "x,y]"}]}, {"d": 4500.0}, {"e": 5}]


def test_an_empty_array_and_arrays_with_blank_spaces_are_fine() -> None:
    assert _read("[]")[0] == []
    assert _read("[ \n ]")[0] == []
    assert _read('[ {"a": 1} ]')[0] == [{"a": 1}]


# ---------------------------------------------------------------------------
# F-0064: a number or literal cut by the edge of a read is not a shorter value
# ---------------------------------------------------------------------------

#: Values whose text a read can cut in the middle: exponents and decimals (with signs), plain and long digits,
#: literals, strings with escapes (a \u escape, a surrogate pair, an escaped quote) and nesting.
_VALUE_KINDS_DOCUMENT = (
    "[1e3, 1.5, -1.5E-3, 2.5e+10, 0, -0, 12, 123456789012345678901234567890, 0.0001, 1E5,"
    ' {"n": [1e3, {"d": 1.25e-2}], "t": true, "f": false, "z": null, "s": "a\\u00e9\\n\\"q\\" \\ud83d\\ude00 end", "x": -12.5e+3},'
    ' "text with , and ] and \\\\ inside", true, null, [], {}, [[1e2], {"k": 7}]]\n'
)


def _expected_objects(text: str) -> list[dict[str, object]]:
    value = json.loads(text)
    return [element for element in value if isinstance(element, dict)]


@pytest.mark.parametrize("read_size", [*range(1, 11), 16, 31, 4096])
@pytest.mark.parametrize("pad", list(range(9)))
def test_every_token_survives_every_cut_of_the_read(monkeypatch: pytest.MonkeyPatch, read_size: int, pad: int) -> None:
    """The text is read in pieces of every size, shifted against the reads: the result is what ``json.loads`` gives."""
    monkeypatch.setattr(common, "_READ_CHARS", read_size)
    text = " " * pad + _VALUE_KINDS_DOCUMENT

    assert _read(text)[0] == _expected_objects(text)
    assert _read(text, tolerant=True) == (_expected_objects(text), [])


@pytest.mark.parametrize("read_size", list(range(1, 11)))
@pytest.mark.parametrize("pad", list(range(9)))
def test_numbers_and_literals_as_lines_of_their_own_are_never_taken_for_bad_lines(monkeypatch: pytest.MonkeyPatch, read_size: int, pad: int) -> None:
    """A lone ``1e3`` cut at the edge of a read used to be a false bad line (and its tail the next one)."""
    monkeypatch.setattr(common, "_READ_CHARS", read_size)
    text = " " * pad + '1e3\n-1.5E-3\n12\ntrue\nnull\n"a,b"\n{"a": 1e3}\n[1e3]\n{"b": [2.5e+2, {"c": 0.5}]}\n'

    objects, invalid = _read(text, tolerant=True)

    assert objects == [{"a": 1000.0}, {"b": [250.0, {"c": 0.5}]}]
    assert invalid == []


def test_the_report_of_the_finding_at_the_real_read_size() -> None:
    """65,533 spaces put ``1e`` at the end of the first 65,536-character read."""
    for element, expected in (("1e3", 1000.0), ("1.5", 1.5), ("1e+3", 1000.0), ("-1.5E-3", -0.0015)):
        text = " " * (common._READ_CHARS - 3) + f'[{element},{{"good":1}}]'  # noqa: SLF001
        assert json.loads(text) == [expected, {"good": 1}]

        assert _read(text)[0] == [{"good": 1}], element
        assert _read(text, tolerant=True) == ([{"good": 1}], []), element


@pytest.mark.parametrize("read_size", [1, 2, 3, 5, 8, 64, 4096])
@pytest.mark.parametrize("pad", [0, 1, 2, 4, 7])
@pytest.mark.parametrize(
    "junk",
    ["1e", "1.", "1e+", "1e-", "01", "--1", "-", "+1", ".5", "1.e3", "tru", "nul", "1e3e4", "1.2.3", "0x10"],
)
def test_a_number_that_is_really_broken_is_still_an_error_at_every_cut(monkeypatch: pytest.MonkeyPatch, read_size: int, pad: int, junk: str) -> None:
    """Waiting for a token to finish must not excuse one that cannot be valid: ``[1e]`` is an error however it is cut."""
    monkeypatch.setattr(common, "_READ_CHARS", read_size)
    text = " " * pad + f'[{junk}, {{"after": 1}}]'
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)

    with pytest.raises(json.JSONDecodeError):
        _read(text)
    objects, invalid = _read(text + "\n" + '{"good": 2}\n', tolerant=True)
    assert objects[-1] == {"good": 2}
    assert invalid == [1]


def test_a_run_of_text_longer_than_any_token_is_not_waited_on(tmp_path: Path) -> None:
    """A long run of letters or digits is garbage, and is not read to its end before it is called one (the bound is a token's length)."""
    path = tmp_path / "out.json"
    path.write_text('{"a": 1}\n' + "z" * 3_000_000 + '\n{"b": 2}\n' + "7" * 100 + "\n", encoding="utf-8")
    invalid: list[int] = []

    tracemalloc.start()
    try:
        objects = list(iter_json_objects_from_file(path, invalid_lines=invalid))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert objects == [{"a": 1}, {"b": 2}]
    assert invalid == [2]
    assert peak < 1_000_000


def test_the_lines_after_a_cut_number_keep_their_true_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    for size in (1, 3, 7):
        monkeypatch.setattr(common, "_READ_CHARS", size)
        objects, invalid = _read('1e3\nnoise\n{"a": 1.5e2}\nmore noise\n', tolerant=True)
        assert objects == [{"a": 150.0}]
        assert invalid == [2, 4], size
