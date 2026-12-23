# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The in-house LevelDB reader of the browser runners (BRW-018, BRW-019; docs/design/14-quality-and-ops.md 14.27).

The files are written by tests/fixtures/browser/leveldb_files.py as LevelDB's format documents describe them.
"""

from __future__ import annotations

from atoami.runners.browser import leveldb
from tests.fixtures.browser import leveldb_files as fx

Row = tuple[int, int, int, str, bytes, bytes | None]


def _read(reader, data: bytes) -> tuple[list[Row], list[tuple[int, str]]]:  # noqa: ANN001 -- read_log or read_table
    problems: list[tuple[int, str]] = []
    records = reader(data, lambda offset, what: problems.append((offset, what)))
    return [(r.row_id, r.offset, r.sequence, r.operation, r.key, r.value) for r in records], problems


def _log(data: bytes) -> tuple[list[Row], list[tuple[int, str]]]:
    return _read(leveldb.read_log, data)


def _table(data: bytes) -> tuple[list[Row], list[tuple[int, str]]]:
    return _read(leveldb.read_table, data)


def _a() -> bytes:
    return fx.batch(10, ("put", b"a", b"1"), ("delete", b"b"), ("put", b"c", b"3"))


# ----------------------------------------------------------------------
# Checksums
# ----------------------------------------------------------------------


def test_crc32c_is_the_castagnoli_checksum() -> None:
    assert leveldb.crc32c(b"123456789") == 0xE3069283
    assert leveldb.crc32c(b"") == 0
    assert leveldb.crc32c(bytes(32)) == 0x8A9136AA
    for data in (b"", b"abc", bytes(range(256))):
        assert leveldb.crc32c(data) == fx.crc32c(data)


# ----------------------------------------------------------------------
# Logs (BRW-018)
# ----------------------------------------------------------------------


def test_a_batch_in_one_block_gives_a_record_per_operation_with_the_sequence_plus_its_position() -> None:
    writer = fx.Log()
    writer.batch(_a()).batch(fx.batch(20, ("put", b"d", b"4")))

    rows, problems = _log(writer.bytes())

    assert problems == []
    assert rows == [
        (0, 0, 10, "put", b"a", b"1"),
        (1, 0, 11, "delete", b"b", None),
        (2, 0, 12, "put", b"c", b"3"),
        (3, writer.offsets[1], 20, "put", b"d", b"4"),
    ]
    assert writer.offsets[1] > 0


def test_a_batch_that_spans_blocks_is_joined_and_starts_at_its_first_physical_record() -> None:
    big = b"x" * 70000
    writer = fx.Log()
    writer.batch(_a()).batch(fx.batch(20, ("put", b"big", big))).batch(fx.batch(30, ("put", b"after", b"z")))

    rows, problems = _log(writer.bytes())

    assert problems == []
    assert [(r[2], r[4], r[5]) for r in rows[3:]] == [(20, b"big", big), (30, b"after", b"z")]
    assert rows[3][1] == writer.offsets[1]
    assert rows[4][1] == writer.offsets[2]
    assert len(writer.data) > 2 * fx.BLOCK


def test_less_than_a_header_at_the_end_of_a_block_is_padding() -> None:
    writer = fx.Log()
    # A value long enough that the record leaves 3 bytes of the block, which the next record does not start in.
    size = next(n for n in range(fx.BLOCK) if fx.HEADER + len(fx.batch(1, ("put", b"k", b"v" * n))) == fx.BLOCK - 3)
    writer.batch(fx.batch(1, ("put", b"k", b"v" * size)))
    assert len(writer.data) == fx.BLOCK - 3
    writer.batch(fx.batch(5, ("put", b"next", b"1")))

    rows, problems = _log(writer.bytes())

    assert problems == []
    assert [r[4] for r in rows] == [b"k", b"next"]
    assert rows[1][1] == fx.BLOCK


def test_an_area_of_zeros_given_in_advance_is_skipped_without_a_warning() -> None:
    writer = fx.Log()
    writer.batch(_a()).fill_block().batch(fx.batch(40, ("put", b"later", b"1")))

    rows, problems = _log(writer.bytes() + bytes(fx.BLOCK))

    assert problems == []
    assert [r[4] for r in rows] == [b"a", b"b", b"c", b"later"]


def test_the_last_batch_cut_by_the_end_of_the_file_ends_the_log_without_a_warning() -> None:
    writer = fx.Log().batch(_a())
    start = len(writer.data)
    data = writer.batch(fx.batch(20, ("put", b"big", b"x" * 70000))).bytes()

    for cut in (start + fx.HEADER - 3, start + fx.HEADER + 2, fx.BLOCK, len(data) - 10):
        rows, problems = _log(data[:cut])
        assert problems == [], cut
        assert [r[4] for r in rows] == [b"a", b"b", b"c"], cut


def test_an_empty_log_has_no_records() -> None:
    assert _log(b"") == ([], [])


# ----------------------------------------------------------------------
# Tables (BRW-018)
# ----------------------------------------------------------------------


def test_a_table_gives_the_records_of_its_blocks_in_order() -> None:
    table = fx.Table()
    table.block([fx.put(b"alpha", 5, b"1"), fx.put(b"alphabet", 6, b"2"), fx.delete(b"beta", 7)])
    table.block([fx.put(b"gamma", 9, b"3")], snappy=True)
    table.block([fx.put(b"zeta", 12, b"4"), fx.put(b"zetas", 13, b"5")], restart_interval=1)

    rows, problems = _table(table.bytes())

    assert problems == []
    assert rows == [
        (0, table.offsets[0], 5, "put", b"alpha", b"1"),
        (1, table.offsets[0], 6, "put", b"alphabet", b"2"),
        (2, table.offsets[0], 7, "delete", b"beta", None),
        (3, table.offsets[1], 9, "put", b"gamma", b"3"),
        (4, table.offsets[2], 12, "put", b"zeta", b"4"),
        (5, table.offsets[2], 13, "put", b"zetas", b"5"),
    ]
    assert table.offsets[1] > table.offsets[0]


def test_a_block_with_a_key_shared_with_the_one_before_and_a_restart_in_the_middle() -> None:
    keys = [b"prefix-%03d" % number for number in range(40)]
    table = fx.Table().block([fx.put(key, number + 1, b"v%d" % number) for number, key in enumerate(keys)], restart_interval=16)

    rows, problems = _table(table.bytes())

    assert problems == []
    assert [r[4] for r in rows] == keys
    assert [r[5] for r in rows] == [b"v%d" % number for number in range(40)]


# ----------------------------------------------------------------------
# Damaged logs (BRW-019)
# ----------------------------------------------------------------------


def test_a_wrong_checksum_drops_the_rest_of_the_block_and_the_next_block_is_read() -> None:
    writer = fx.Log()
    writer.batch(_a())
    damaged = len(writer.data)
    writer.raw(fx.physical(fx.FULL, fx.batch(50, ("put", b"bad", b"1")), checksum=0x12345678))
    # Looks like a good record, and is in the same block as the damaged one.
    writer.batch(fx.batch(60, ("put", b"same-block", b"1")))
    writer.fill_block().batch(fx.batch(70, ("put", b"next-block", b"1")))

    rows, problems = _log(writer.bytes())

    assert [r[4] for r in rows] == [b"a", b"b", b"c", b"next-block"]
    assert problems == [(damaged, "checksum mismatch")]


def test_a_wrong_length_that_runs_past_the_block_drops_the_block_and_warns() -> None:
    writer = fx.Log()
    writer.batch(_a())
    damaged = len(writer.data)
    writer.raw(fx.physical(fx.FULL, b"0123456789")[:4] + (fx.BLOCK).to_bytes(2, "little") + bytes([fx.FULL]))
    writer.fill_block().batch(fx.batch(70, ("put", b"next-block", b"1")))
    writer.batch(fx.batch(80, ("put", b"last", b"1")))

    rows, problems = _log(writer.bytes())

    assert [r[4] for r in rows] == [b"a", b"b", b"c", b"next-block", b"last"]
    assert [offset for offset, _ in problems] == [damaged]


def test_an_unknown_type_drops_only_that_record() -> None:
    writer = fx.Log()
    writer.batch(_a())
    damaged = len(writer.data)
    writer.raw(fx.physical(7, b"whatever"))
    writer.batch(fx.batch(60, ("put", b"after", b"1")))

    rows, problems = _log(writer.bytes())

    assert [r[4] for r in rows] == [b"a", b"b", b"c", b"after"]
    assert [offset for offset, _ in problems] == [damaged]


def test_a_last_or_middle_without_a_first_is_dropped_and_reading_goes_on() -> None:
    writer = fx.Log()
    writer.batch(_a())
    middle, last = len(writer.data), len(writer.data) + fx.HEADER + 3
    writer.raw(fx.physical(fx.MIDDLE, b"abc")).raw(fx.physical(fx.LAST, b"def"))
    writer.batch(fx.batch(60, ("put", b"after", b"1")))

    rows, problems = _log(writer.bytes())

    assert [r[4] for r in rows] == [b"a", b"b", b"c", b"after"]
    assert [offset for offset, _ in problems] == [middle, last]


def test_a_first_that_follows_an_unfinished_batch_drops_the_unfinished_one() -> None:
    writer = fx.Log()
    first = len(writer.data)
    writer.raw(fx.physical(fx.FIRST, b"unfinished"))
    writer.batch(fx.batch(60, ("put", b"after", b"1")))

    rows, problems = _log(writer.bytes())

    assert [r[4] for r in rows] == [b"after"]
    assert [offset for offset, _ in problems] == [first]


def test_a_batch_with_fewer_operations_than_it_counts_is_dropped() -> None:
    writer = fx.Log()
    writer.batch(fx.batch(5, ("put", b"short", b"1"), count=3)).batch(fx.batch(9, ("put", b"more", b"1"), ("put", b"than", b"1"), count=1))
    offsets = list(writer.offsets)
    writer.batch(_a())

    rows, problems = _log(writer.bytes())

    assert [r[4] for r in rows] == [b"a", b"b", b"c"]
    assert [offset for offset, _ in problems] == offsets


# ----------------------------------------------------------------------
# Damaged tables (BRW-019)
# ----------------------------------------------------------------------


def test_a_table_with_another_magic_number_or_a_short_file_is_not_read() -> None:
    data = fx.Table().block([fx.put(b"a", 1, b"1")]).bytes(magic=0x1122334455667788)
    short = b"too short for a footer"

    for content in (data, short):
        rows, problems = _table(content)
        assert rows == []
        assert [what for _, what in problems] == ["table footer is not valid"]
    assert _table(data)[1][0][0] == len(data) - 48


def test_a_block_of_compression_type_two_or_snappy_that_cannot_be_expanded_is_skipped() -> None:
    zstd_contents = fx.block_contents([(fx.internal_key(b"z", 3), b"zstd")])
    garbage = fx.with_trailer(b"\xff\xff\xff\xff\xff\xff\xff\xff", 1)
    table = fx.Table()
    table.block([fx.put(b"a", 1, b"1")])
    table.block([fx.put(b"b", 2, b"2")], stored=fx.with_trailer(zstd_contents, 2))
    table.block([fx.put(b"c", 3, b"3")], stored=garbage)
    table.block([fx.put(b"d", 4, b"4")], snappy=True)

    rows, problems = _table(table.bytes())

    assert [r[4] for r in rows] == [b"a", b"d"]
    assert [r[0] for r in rows] == [0, 1]
    assert [offset for offset, _ in problems] == [table.offsets[1], table.offsets[2]]


def test_a_snappy_block_whose_output_is_not_the_length_it_declares_is_skipped() -> None:
    contents = fx.block_contents([(fx.internal_key(b"key", 7), b"value")])
    literals = fx.snappy_literals(contents)
    shorter, longer = bytes([1]) + literals[1:], bytes([len(contents) + 1]) + literals[1:]
    table = fx.Table()
    table.block([fx.put(b"a", 1, b"1")])
    table.block([fx.put(b"b", 2, b"2")], stored=fx.with_trailer(shorter, 1))
    table.block([fx.put(b"c", 3, b"3")], stored=fx.with_trailer(longer, 1))
    table.block([fx.put(b"d", 4, b"4")], snappy=True)

    rows, problems = _table(table.bytes())

    assert [r[4] for r in rows] == [b"a", b"d"]
    assert [offset for offset, _ in problems] == [table.offsets[1], table.offsets[2]]


def test_a_block_that_does_not_fit_its_restart_array_or_key_is_skipped() -> None:
    no_trailer = fx.with_trailer(fx.block_contents([(b"short", b"v")]))  # an internal key must end in 8 bytes
    bad_restarts = fx.with_trailer(b"\x00\x01\x01a1" + (999).to_bytes(4, "little"))
    table = fx.Table()
    table.block([fx.put(b"a", 1, b"1")])
    table.block([fx.put(b"b", 2, b"2")], stored=no_trailer)
    table.block([fx.put(b"c", 3, b"3")], stored=bad_restarts)

    rows, problems = _table(table.bytes())

    assert [r[4] for r in rows] == [b"a"]
    assert [offset for offset, _ in problems] == [table.offsets[1], table.offsets[2]]
