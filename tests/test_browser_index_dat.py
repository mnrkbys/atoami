# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Internet Explorer's index.dat through the browser runners (BRW-077; docs/design/14-quality-and-ops.md 14.27; ADR-0160).

The files are written by tests/fixtures/browser/index_dat.py from libmsiecf's format document.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser.index_dat import FILETIME_A, FILETIME_B, FILETIME_MAX, UNUSED_HASH, IndexDat, fat

if TYPE_CHECKING:
    from pathlib import Path

HISTORY = "alice/AppData/Local/Microsoft/Windows/History/History.IE5/index.dat"
WEEKLY = "alice/AppData/Local/Microsoft/Windows/History/History.IE5/MSHist012013031020130311/index.dat"
CONTENT = "alice/AppData/Local/Microsoft/Windows/Temporary Internet Files/Content.IE5/index.dat"
TIME_A = "2013-03-10T00:00:00.123456Z"
TIME_B = "2013-03-10T01:00:00.123456Z"


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability="ie_index_dat", output_dir=tmp_path / "out"
    )
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability="ie_index_dat")
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


def _by_id(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(row["row_id"], []).append(row)
    return grouped


def _times(rows: list[dict[str, Any]]) -> dict[str, str | None]:
    return {row["time_kind"]: row["timestamp"] for row in rows}


def _details(row: dict[str, Any]) -> dict[str, Any]:
    held = row["details"]
    return json.loads(held) if isinstance(held, str) else (held or {})


@pytest.fixture
def artifact(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    root.mkdir()
    return root


def test_a_version_5_2_cache_record_keeps_every_field_and_its_times(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    index.url(
        "https://example.test/a%20b",
        filename="a[1].htm",
        size=100,
        size_high=1,
        hits=7,
        flags=0x41,
        directory=1,
        secondary=FILETIME_A,
        primary=FILETIME_B,
        expiration=fat(2013, 3, 11, 12, 30, 10),
        last_checked=fat(2013, 3, 10, 8, 0, 2),
        last_sync=fat(2013, 3, 9, 23, 59, 58),
        data=b"\x01\x02payload",
    )
    index.write(artifact / CONTENT)

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    first = rows[0]
    assert (first["browser"], first["profile"], first["db_version"], first["source_file"]) == ("internet_explorer", None, "5.2", CONTENT)
    assert (first["record_type"], first["location"], first["filename"], first["cache_directory"]) == (
        "URL",
        "https://example.test/a%20b",
        "a[1].htm",
        "EFGH5678",
    )
    assert (first["cached_file_size"], first["hit_count"], first["cache_entry_flags"], first["data"]) == (
        (1 << 32) | 100,
        7,
        0x41,
        b"\x01\x02payload".hex(),
    )
    assert (first["expiration_time_fat"], first["last_checked_time_fat"], first["last_sync_time_fat"]) == (
        "2013-03-11T12:30:10",
        "2013-03-10T08:00:02",
        "2013-03-09T23:59:58",
    )
    # The primary time is at offset 16 and the secondary at 8; the file order is the reverse of the names.
    assert _times(rows) == {"primary_time": TIME_B, "secondary_time": TIME_A}
    assert first["local_secondary_time"] is None


def test_a_version_4_7_record_has_its_own_layout_and_a_filetime_expiration(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("4.7")
    index.url(
        "https://old.test/",
        filename="o.gif",
        size=9,
        hits=3,
        flags=1,
        secondary=FILETIME_A,
        primary=FILETIME_B,
        expiration=FILETIME_B,
        last_checked=fat(2002, 5, 6, 7, 8, 10),
        last_sync=fat(2002, 5, 7),
        data=b"d",
    )
    index.write(artifact / CONTENT)

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert _times(rows) == {"primary_time": TIME_B, "secondary_time": TIME_A, "expiration_time": TIME_B}
    first = rows[0]
    assert (first["db_version"], first["location"], first["filename"], first["cached_file_size"], first["hit_count"], first["cache_entry_flags"]) == (
        "4.7",
        "https://old.test/",
        "o.gif",
        9,
        3,
        1,
    )
    assert (first["expiration_time_fat"], first["last_checked_time_fat"], first["last_sync_time_fat"], first["data"]) == (
        None,
        "2002-05-06T07:08:10",
        "2002-05-07T00:00:00",
        b"d".hex(),
    )


@pytest.mark.parametrize("version", ["4.7", "5.2"])
def test_a_redirect_and_a_leak_record_have_the_columns_they_hold(tmp_path: Path, artifact: Path, version: str) -> None:
    index = IndexDat(version)
    index.redr("https://redirected.test/")
    index.leak("leaked.tmp", size=33, directory=0, last_sync=fat(2010, 1, 2, 3, 4, 6))
    index.write(artifact / CONTENT)

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    grouped = _by_id(rows)
    redr, leak = grouped[0][0], grouped[1][0]
    assert (redr["record_type"], redr["location"], redr["filename"], redr["cached_file_size"], redr["time_kind"]) == (
        "REDR",
        "https://redirected.test/",
        None,
        None,
        None,
    )
    assert (leak["record_type"], leak["filename"], leak["cache_directory"], leak["cached_file_size"], leak["last_sync_time_fat"]) == (
        "LEAK",
        "leaked.tmp",
        "ABCD1234",
        33,
        "2010-01-02T03:04:06",
    )
    assert (leak["location"], leak["hit_count"], leak["time_kind"]) == (None, None, None)


def test_a_daily_or_weekly_history_keeps_its_local_secondary_time_as_text(tmp_path: Path, artifact: Path) -> None:
    for version, path in (("5.2", WEEKLY), ("4.7", HISTORY)):
        index = IndexDat(version)
        index.url("Visited: alice@https://example.test/", secondary=FILETIME_A, primary=FILETIME_B, directory=0xFE)
        index.write(artifact / path)

    _, rows = _run(tmp_path, artifact)

    weekly = [row for row in rows if row["source_file"] == WEEKLY]
    plain = [row for row in rows if row["source_file"] == HISTORY]
    # The folder named MSHist01... holds local times: the secondary time is text, not a point on the UTC axis.
    assert [(row["time_kind"], row["timestamp"]) for row in weekly] == [("primary_time", TIME_B)]
    assert (weekly[0]["local_secondary_time"], weekly[0].get("secondary_time_unix_ms")) == (
        "2013-03-10T00:00:00.123456",
        None,
    )
    # History.IE5 itself holds UTC times in both.
    assert _times(plain) == {"primary_time": TIME_B, "secondary_time": TIME_A}
    assert plain[0]["local_secondary_time"] is None


def test_the_hash_tables_decide_which_records_are_read(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    first = index.url("https://one.test/", primary=FILETIME_A)
    second = index.url("https://two.test/", primary=FILETIME_A)
    index.url("https://orphan.test/", primary=FILETIME_A)  # in no table: a record left in a freed block
    stray = index.stray()
    beyond = 0x40000
    items = [
        (0x10, first),
        (UNUSED_HASH, UNUSED_HASH),
        (0x20, second),
        (0x30, first),  # the same record twice is one row
        (0x40, stray),  # a block that holds no record
        (0x50, beyond),  # outside the file
        (0x60, first + 1),  # not a multiple of 128
        (0x70, 0x3F80),  # below the first record
        (0x80, 0x80),  # the hash equal to the offset: unused
    ]
    index.write(artifact / HISTORY, tables=[items])

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert [(row["row_id"], row["location"]) for row in rows] == [(0, "https://one.test/"), (1, "https://two.test/")]


def test_a_second_hash_table_is_followed(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    a = index.url("https://one.test/")
    b = index.url("https://two.test/")
    index.write(artifact / HISTORY, tables=[[(0x10, a)], [(0x20, b)]])

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert [row["location"] for row in rows] == ["https://one.test/", "https://two.test/"]


@pytest.mark.parametrize(
    ("following", "reason"),
    [
        (0x30000, "lies outside the file"),
        (0x5000, "has no HASH signature"),  # the records' blocks, which hold no table
        (0x4000, "loop"),
    ],
)
def test_a_table_that_cannot_be_followed_ends_the_walk_with_the_rows_so_far(tmp_path: Path, artifact: Path, following: int, reason: str) -> None:
    index = IndexDat("5.2")
    a = index.url("https://one.test/")
    for _ in range(40):  # the file reaches past a whole table at 0x5000, which holds a record, not a table
        index.stray()
    index.write(artifact / HISTORY, tables=[[(0x10, a)]], next_offsets=[following])

    context, rows = _run(tmp_path, artifact)

    assert [row["location"] for row in rows] == ["https://one.test/"]
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]
    assert reason in context.warnings[0]
    assert HISTORY in context.warnings[0]


def test_a_cache_directory_number_outside_the_table_is_kept_in_details(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    index.url("https://in.test/", directory=1)
    index.url("https://out.test/", directory=0xFE)
    index.write(artifact / CONTENT)

    _, rows = _run(tmp_path, artifact)

    by_location = {row["location"]: row for row in rows}
    assert by_location["https://in.test/"]["cache_directory"] == "EFGH5678"
    assert "cache_directory_index" not in _details(by_location["https://in.test/"])
    assert by_location["https://out.test/"]["cache_directory"] is None
    assert _details(by_location["https://out.test/"])["cache_directory_index"] == 0xFE


def test_a_location_that_is_not_utf8_is_null_and_kept_as_hexadecimal(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    index.url(b"https://example.test/\xff\xfe", filename="f.htm")
    index.write(artifact / CONTENT)

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert rows[0]["location"] is None
    assert _details(rows[0])["undecodable_columns"] == {"location": b"https://example.test/\xff\xfe".hex()}
    assert rows[0]["filename"] == "f.htm"


def test_a_fat_date_time_of_zero_or_an_impossible_date_is_null(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    index.url("https://example.test/", expiration=0, last_checked=fat(2013, 13, 40), last_sync=0xFFFFFFFF)
    index.write(artifact / CONTENT)

    _, rows = _run(tmp_path, artifact)

    assert (rows[0]["expiration_time_fat"], rows[0]["last_checked_time_fat"], rows[0]["last_sync_time_fat"]) == (None, None, None)


def test_a_time_that_is_zero_or_the_largest_value_is_no_time(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    index.url("https://example.test/", secondary=0, primary=FILETIME_MAX)
    index.write(artifact / CONTENT)

    _, rows = _run(tmp_path, artifact)

    assert [row["time_kind"] for row in rows] == [None]
    assert _details(rows[0])["unconvertible_times"] == {"primary_time": FILETIME_MAX}


@pytest.mark.parametrize("version", ["5.3", "9.9", "", "5.2x"])
def test_a_file_of_another_version_gives_no_rows_and_a_warning(tmp_path: Path, artifact: Path, version: str) -> None:
    data = IndexDat("5.2")
    data.url("https://example.test/")
    raw = bytearray(data.build())
    raw[24:28] = (version.encode() + b"\0\0\0\0")[:4]
    path = artifact / HISTORY
    path.parent.mkdir(parents=True)
    path.write_bytes(bytes(raw))

    context, rows = _run(tmp_path, artifact)

    assert rows == []
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]
    assert HISTORY in context.warnings[0]


def test_a_file_without_the_signature_is_skipped_silently(tmp_path: Path, artifact: Path) -> None:
    real = IndexDat("5.2")
    real.url("https://example.test/")
    real.write(artifact / HISTORY)
    other = artifact / "alice" / "Documents" / "index.dat"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"not an MSIE cache file" * 10)

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert [row["source_file"] for row in rows] == [HISTORY]


def test_a_directory_with_neither_a_profile_nor_internet_explorer_files_is_not_found(tmp_path: Path, artifact: Path) -> None:
    (artifact / "alice" / "Documents").mkdir(parents=True)
    (artifact / "alice" / "Documents" / "notes.txt").write_text("x", encoding="utf-8")

    with pytest.raises(FileNotFoundError, match="E_INPUT_NOT_FOUND"):
        _run(tmp_path, artifact)


def test_each_user_directory_with_an_index_dat_is_read_on_its_own(tmp_path: Path, artifact: Path) -> None:
    for user in ("alice", "bob"):
        index = IndexDat("5.2")
        index.url(f"https://{user}.test/")
        index.write(artifact / HISTORY.replace("alice", user))

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert sorted((row["source_file"].split("/")[0], row["location"]) for row in rows) == [
        ("alice", "https://alice.test/"),
        ("bob", "https://bob.test/"),
    ]


def _write_cut(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def test_a_record_whose_declared_blocks_are_not_in_the_file_is_skipped_and_the_walk_goes_on(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    ok = index.url("https://ok.test/")
    long = index.url("https://example.test/" + "x" * 200)  # three blocks, placed last
    raw = index.build(tables=[[(0x10, long), (0x20, ok)]])
    _write_cut(artifact / HISTORY, raw[: long + 120])  # the file ends inside the long record's second block

    context, rows = _run(tmp_path, artifact)

    assert [row["location"] for row in rows] == ["https://ok.test/"]
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]
    assert "declares 3 blocks" in context.warnings[0]


def test_a_record_that_declares_no_blocks_is_skipped_with_a_warning(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    zero = index.url("https://zero.test/")
    ok = index.url("https://ok.test/")
    raw = bytearray(index.build(tables=[[(0x10, zero), (0x20, ok)]]))
    raw[zero + 4 : zero + 8] = bytes(4)
    _write_cut(artifact / HISTORY, bytes(raw))

    context, rows = _run(tmp_path, artifact)

    assert [row["location"] for row in rows] == ["https://ok.test/"]
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]


def test_a_hash_table_cut_short_ends_the_walk_with_a_warning(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    index.url("https://one.test/")
    _write_cut(artifact / HISTORY, index.build()[: 0x4000 + 24])  # the HASH signature and the first items, and no more

    context, rows = _run(tmp_path, artifact)

    assert rows == []
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]
    assert "lies outside the file" in context.warnings[0]


# F-0073: a record in a freed block stays a row, with the allocation bitmap's and the hash entry's say on it.
ALLOCATED, DEALLOCATED = "allocated", "deallocated"
ENTRY_UNUSED, ENTRY_IN_USE = "allocated_entry_unused", "deallocated_entry_in_use"
UNUSED_FLAG_ENTRY = 0x00000001  # the "invalid URL record" value: only the unused flag set
DEALLOCATED_ENTRY = 0x00000041  # a hash value of 1 with the unused flag, so the flag is what counts, not the whole word


@pytest.mark.parametrize("version", ["4.7", "5.2"])
def test_the_allocation_state_combines_the_bitmap_with_the_hash_entry(tmp_path: Path, artifact: Path, version: str) -> None:
    index = IndexDat(version)
    live = index.url("https://live.test/")
    freed = index.url("https://freed.test/")
    listed_as_unused = index.url("https://listed.test/")
    in_use_but_free = index.url("https://free.test/")
    locked = index.url("https://locked.test/")
    index.deallocated = {freed, in_use_but_free}
    items = [
        (0x10, live),
        (UNUSED_FLAG_ENTRY, freed),
        (DEALLOCATED_ENTRY, listed_as_unused),
        (0x20, in_use_but_free),
        (0x02, locked),  # locked is not unused
    ]
    index.write(artifact / CONTENT, tables=[items])

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert [(row["location"], row["allocation_state"]) for row in rows] == [
        ("https://live.test/", ALLOCATED),
        ("https://freed.test/", DEALLOCATED),
        ("https://listed.test/", ENTRY_UNUSED),
        ("https://free.test/", ENTRY_IN_USE),
        ("https://locked.test/", ALLOCATED),
    ]
    assert [row["row_id"] for row in rows] == [0, 1, 2, 3, 4]  # a freed record is numbered like any other, in the order the entries are met


def test_a_redirect_and_a_leak_record_have_an_allocation_state_too(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    redr = index.redr("https://redirected.test/")
    leak = index.leak("leaked.tmp")
    index.deallocated = {redr}
    index.write(artifact / CONTENT, tables=[[(UNUSED_FLAG_ENTRY, redr), (0x10, leak)]])

    _, rows = _run(tmp_path, artifact)

    assert [(row["record_type"], row["allocation_state"]) for row in rows] == [("REDR", DEALLOCATED), ("LEAK", ALLOCATED)]


def test_a_record_several_entries_point_to_is_in_use_when_any_entry_is(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    shared = index.url("https://shared.test/")
    other = index.url("https://other.test/")
    index.deallocated = {other}
    index.write(artifact / CONTENT, tables=[[(UNUSED_FLAG_ENTRY, shared), (0x10, shared), (0x20, other), (UNUSED_FLAG_ENTRY, other)]])

    _, rows = _run(tmp_path, artifact)

    assert [(row["location"], row["allocation_state"]) for row in rows] == [
        ("https://shared.test/", ALLOCATED),
        ("https://other.test/", ENTRY_IN_USE),
    ]


def test_a_record_is_allocated_only_when_every_one_of_its_blocks_is(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    long = index.url("https://example.test/" + "x" * 200)  # three blocks
    raw = bytearray(index.build(tables=[[(0x10, long)]]))
    block = (long - 0x4000) // 128 + 2
    raw[592 + block // 8] &= ~(1 << (block % 8)) & 0xFF  # the last block of the record is freed
    _write_cut(artifact / CONTENT, bytes(raw))

    _, rows = _run(tmp_path, artifact)

    assert [row["allocation_state"] for row in rows] == [ENTRY_IN_USE]  # its only entry is in use, and the bitmap disagrees


def test_a_record_the_bitmap_does_not_reach_has_no_allocation_state() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from atoami.runners.browser import msiecf  # noqa: PLC0415

    data = bytes(0x4000 + 128 * 200_000)  # the bitmap holds (0x4000 - 592) * 8 = 126,336 blocks
    reached = SimpleNamespace(data=data)
    assert msiecf._Records.is_allocated(reached, 0x4000 + 128 * 126_335, 1) is False  # noqa: SLF001
    assert msiecf._Records.is_allocated(reached, 0x4000 + 128 * 126_336, 1) is None  # noqa: SLF001
    assert msiecf._Records.is_allocated(reached, 0x4000 + 128 * 126_335, 2) is None  # noqa: SLF001


@pytest.mark.parametrize(
    ("size", "stored"),
    [
        ((1 << 63) - 1, (1 << 63) - 1),  # the largest value an INTEGER holds
        (1 << 63, None),
        ((1 << 64) - 1, None),
    ],
)
def test_a_file_size_an_integer_cannot_hold_is_null_and_kept_with_a_warning(tmp_path: Path, artifact: Path, size: int, stored: int | None) -> None:
    """F-0075: the 32-bit halves join as an unsigned number; one past 2**63 - 1 must not stop the file's other records."""
    index = IndexDat("5.2")
    index.url("https://before.test/", size=5, hits=1)
    index.url("https://huge.test/", size=size & 0xFFFFFFFF, size_high=size >> 32, hits=2)
    index.url("https://after.test/", size=7, hits=3)
    index.write(artifact / CONTENT)

    context, rows = _run(tmp_path, artifact)

    assert [(row["location"], row["cached_file_size"], row["hit_count"]) for row in rows] == [
        ("https://before.test/", 5, 1),
        ("https://huge.test/", stored, 2),
        ("https://after.test/", 7, 3),
    ]
    if stored is None:
        assert _details(rows[1])["mismatched_columns"] == {"cached_file_size": size}
        assert _codes(context) == ["W_BROWSER_VALUE_TYPE_MISMATCH"]
        assert "cached_file_size" in context.warnings[0]
        assert CONTENT in context.warnings[0]
    else:
        assert "mismatched_columns" not in _details(rows[1])
        assert _codes(context) == []


# F-0081: a string that does not start in the variable area, or is not ended inside the record, is no string the record holds.
LOCATION_AT = {"5.2": 52, "4.7": 56}  # the offset of the location field in a URL record, per version
FILENAME_AT = {"5.2": 60, "4.7": 64}


def _patched(index: IndexDat, tables: list[list[tuple[int, int]]], patches: dict[int, bytes]) -> bytes:
    raw = bytearray(index.build(tables=tables))
    for at, value in patches.items():
        raw[at : at + len(value)] = value
    return bytes(raw)


@pytest.mark.parametrize("version", ["4.7", "5.2"])
@pytest.mark.parametrize("relative", [1, 8, 56, 96, 100, 103])
def test_a_location_that_starts_inside_the_fixed_fields_is_null_and_kept_with_a_warning(
    tmp_path: Path, artifact: Path, version: str, relative: int
) -> None:
    index = IndexDat(version)
    before = index.url("https://before.test/", filename="b.htm", hits=1)
    bad = index.url("https://bad.test/", filename="x.htm", hits=2)
    after = index.url("https://after.test/", filename="a.htm", hits=3)
    raw = _patched(index, [[(0x10, before), (0x20, bad), (0x30, after)]], {bad + LOCATION_AT[version]: relative.to_bytes(4, "little")})
    _write_cut(artifact / CONTENT, raw)

    context, rows = _run(tmp_path, artifact)

    assert [(row["location"], row["filename"], row["hit_count"]) for row in rows] == [
        ("https://before.test/", "b.htm", 1),
        (None, "x.htm", 2),  # the other columns of the record stay
        ("https://after.test/", "a.htm", 3),
    ]
    assert _details(rows[1])["invalid_columns"]["location"] == {"offset": relative, "reason": "starts outside the variable area of the record"}
    assert "invalid_columns" not in _details(rows[0])
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]
    assert "location" in context.warnings[0]
    assert CONTENT in context.warnings[0]


def test_a_location_past_the_end_of_the_record_is_null_and_kept_with_a_warning(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    bad = index.url("https://bad.test/")
    ok = index.url("https://ok.test/")
    _write_cut(artifact / CONTENT, _patched(index, [[(0x10, bad), (0x20, ok)]], {bad + 52: (128 * 4).to_bytes(4, "little")}))

    context, rows = _run(tmp_path, artifact)

    assert [row["location"] for row in rows] == [None, "https://ok.test/"]
    assert _details(rows[0])["invalid_columns"]["location"]["offset"] == 128 * 4
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]


def test_a_redirect_whose_string_has_no_end_is_null_and_its_bytes_are_kept(tmp_path: Path, artifact: Path) -> None:
    index = IndexDat("5.2")
    redr = index.redr("https://redirect.test/")
    ok = index.url("https://ok.test/")
    raw = bytearray(index.build(tables=[[(0x10, redr), (0x20, ok)]]))
    raw[redr + 16 : redr + 128] = b"U" * 112  # the rest of the record is text with no end
    _write_cut(artifact / CONTENT, bytes(raw))

    context, rows = _run(tmp_path, artifact)

    assert [(row["record_type"], row["location"]) for row in rows] == [("REDR", None), ("URL", "https://ok.test/")]
    kept = _details(rows[0])["invalid_columns"]["location"]
    assert kept == {"offset": 16, "reason": "has no end-of-string character before the end of the record", "raw": (b"U" * 112).hex()}
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]


@pytest.mark.parametrize("relative", [40, 96, 100, 103])
def test_a_filename_of_a_leak_record_that_starts_in_the_fixed_fields_is_null(tmp_path: Path, artifact: Path, relative: int) -> None:
    index = IndexDat("5.2")
    leak = index.leak("leaked.tmp", size=3)
    ok = index.leak("fine.tmp", size=4)
    _write_cut(artifact / CONTENT, _patched(index, [[(0x10, leak), (0x20, ok)]], {leak + 60: relative.to_bytes(4, "little")}))

    context, rows = _run(tmp_path, artifact)

    assert [(row["filename"], row["cached_file_size"]) for row in rows] == [(None, 3), ("fine.tmp", 4)]
    assert _details(rows[0])["invalid_columns"]["filename"]["offset"] == relative
    assert _codes(context) == ["W_BROWSER_INDEX_DAT_INVALID"]


@pytest.mark.parametrize("version", ["4.7", "5.2"])
def test_the_regular_positions_of_the_strings_of_every_record_are_still_read(tmp_path: Path, artifact: Path, version: str) -> None:
    index = IndexDat(version)
    index.url("https://url.test/", filename="u.htm")
    index.redr("https://redirected.test/")
    index.leak("leaked.tmp")
    index.write(artifact / CONTENT)

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert [(row["location"], row["filename"]) for row in rows] == [
        ("https://url.test/", "u.htm"),
        ("https://redirected.test/", None),
        (None, "leaked.tmp"),
    ]
    assert not any("invalid_columns" in _details(row) for row in rows)


@pytest.mark.parametrize("version", ["4.7", "5.2"])
def test_the_first_byte_after_the_fixed_fields_is_where_a_string_may_start(tmp_path: Path, artifact: Path, version: str) -> None:
    """The boundary: 104 for a URL or LEAK record (the generator's own place) and 16 for a REDR record are read; one byte less is not."""
    index = IndexDat(version)
    url = index.url("https://url.test/", filename="u.htm")
    leak = index.leak("leaked.tmp")
    redr = index.redr("https://redirected.test/")
    index.write(artifact / CONTENT, tables=[[(0x10, url), (0x20, leak), (0x30, redr)]])
    raw = (artifact / CONTENT).read_bytes()
    assert int.from_bytes(raw[url + LOCATION_AT[version] : url + LOCATION_AT[version] + 4], "little") == 104  # noqa: PLR2004
    assert int.from_bytes(raw[leak + 60 : leak + 64], "little") == 104  # noqa: PLR2004

    context, rows = _run(tmp_path, artifact)

    assert _codes(context) == []
    assert [(row["location"], row["filename"]) for row in rows] == [
        ("https://url.test/", "u.htm"),
        (None, "leaked.tmp"),
        ("https://redirected.test/", None),
    ]
