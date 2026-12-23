# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The in-house application of ESE transaction logs (ESE-001 to ESE-007; docs/design/14-quality-and-ops.md 14.18, ADR-0074).

``tests/fixtures/ese/<scenario>/`` holds a dirty database the Windows ESE engine left, its logs, and ``expected.json``: the rows
and a digest of every line of every tree of what ``esentutl /r`` made of it. The scenarios and the script that makes them are
described in ``tests/fixtures/ese/README.md``. No value comes from a real host.
"""

from __future__ import annotations

import hashlib
import json
import lzma
import shutil
import struct
import tracemalloc
from contextlib import ExitStack
from pathlib import Path

import pytest
from dissect.database.ese import ESE

from atoami.runners import ese, ese_replay
from atoami.runners.ese_replay import checksum, database, logfile, records
from tests.ese_oracle import digest, rows

FIXTURES = Path(__file__).parent / "fixtures" / "ese"
SCENARIOS = sorted(path.name for path in FIXTURES.iterdir() if path.is_dir())
CLEAN_SHUTDOWN = 3


def _unpack(scenario: str, destination: Path) -> Path:
    """The scenario's databases and logs as plain files in ``destination``."""
    destination.mkdir(parents=True, exist_ok=True)
    for packed in (FIXTURES / scenario).glob("*.xz"):
        (destination / packed.stem).write_bytes(lzma.decompress(packed.read_bytes()))
    return destination


def _expected(scenario: str) -> dict[str, dict[str, object]]:
    return json.loads((FIXTURES / scenario / "expected.json").read_text(encoding="utf-8"))


def _sha256(directory: Path) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(directory.iterdir())}


def _replay(directory: Path, tmp_path: Path, name: str = "Db.edb") -> ese_replay.Outcome:
    return ese_replay.replay(directory / name, tmp_path / "work", name)


def _fix_checksum(log: bytearray, sector: int, number: int) -> None:
    segment = bytes(log[number * sector : (number + 1) * sector])
    struct.pack_into("<Q", log, number * sector, checksum.segment_checksum(segment, number))


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_replay_gives_what_esentutl_recovery_gives(scenario: str, tmp_path: Path) -> None:
    """ESE-001, ESE-002, ESE-004: every table's rows and every line of every tree are the oracle's."""
    directory = _unpack(scenario, tmp_path / "evidence")
    before = _sha256(directory)
    for name, expected in _expected(scenario).items():
        outcome = _replay(directory, tmp_path, name)
        assert outcome.reason is None, f"{scenario}/{name}: {outcome.reason}"
        assert outcome.path is not None
        assert outcome.unused is None
        assert rows(outcome.path) == expected["rows"]
        assert digest(outcome.path) == expected["nodes"]
        assert database.read_header(outcome.path.read_bytes()[:4096]).state == CLEAN_SHUTDOWN  # type: ignore[union-attr]
    assert _sha256(directory) == before


def _bad_checksums(path: Path) -> list[str]:
    """What is wrong with the checksums and headers of an ESE database file: each data page's checksum(s), and the two header pages."""
    data = path.read_bytes()
    header = database.read_header(data[:4096])
    assert header is not None
    size = header.page_size
    problems = []
    for index in range(2):  # the database header and its shadow
        page = data[index * size : (index + 1) * size]
        words = struct.unpack_from(f"<{size // 4}I", page)
        expected = 0x89ABCDEF
        for word in words[1:]:
            expected ^= word
        if words[0] != expected:
            problems.append(f"header {index}: checksum")
        if struct.unpack_from("<I", page, 52)[0] != CLEAN_SHUTDOWN:
            problems.append(f"header {index}: state")
    for number in range(1, len(data) // size - 2):  # logical page 0 is the shadow header, checked above
        page = bytearray(data[(number + 1) * size : (number + 2) * size])
        if not any(page):
            continue
        stored = bytes(page[:8]) + bytes(page[40:64]) * (size > 8192)
        checksum.set_page_checksum(page, number)
        if stored != bytes(page[:8]) + bytes(page[40:64]) * (size > 8192):
            problems.append(f"page {number}")
    return problems


def test_the_page_checksum_is_the_one_the_windows_engine_wrote_in_every_page_of_the_originals() -> None:
    """The oracle of the checksum: the engine's own pages, small and large, are reproduced bit for bit (F-0080)."""
    for name, compressed in [
        ("update", FIXTURES / "update" / "Db.edb.xz"),
        ("webcache", FIXTURES.parent / "browser" / "webcache" / "WebCacheV01.dat.xz"),
    ]:
        data = lzma.decompress(compressed.read_bytes())
        size = database.read_header(data[:4096]).page_size  # type: ignore[union-attr]
        checked = 0
        for number in range(len(data) // size - 2):
            page = bytearray(data[(number + 1) * size : (number + 2) * size])
            if not any(page) or number == 0:  # an empty page, and the shadow header
                continue
            original = bytes(page[:8]) + bytes(page[40:64]) * (size > 8192)
            checksum.set_page_checksum(page, number)
            assert bytes(page[:8]) + bytes(page[40:64]) * (size > 8192) == original, f"{name} page {number}"
            checked += 1
        assert checked > 20  # noqa: PLR2004


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_the_replayed_copy_has_valid_checksums_and_two_clean_headers(scenario: str, tmp_path: Path) -> None:
    """F-0080: every page the replay wrote holds its checksum, and the header and its shadow agree on the clean state with valid checksums."""
    directory = _unpack(scenario, tmp_path / "evidence")
    for name in _expected(scenario):
        outcome = _replay(directory, tmp_path, name)
        assert outcome.path is not None
        assert _bad_checksums(outcome.path) == [], f"{scenario}/{name}"


def test_the_two_databases_of_one_log_series_each_get_only_their_own_records(tmp_path: Path) -> None:
    """ESE-004: the rows of the two databases differ, and each matches its own oracle (see the parametrized test)."""
    directory = _unpack("twodb", tmp_path / "evidence")
    first, second = (rows(_replay(directory, tmp_path, name).path) for name in ("Db.edb", "Db2.edb"))  # type: ignore[arg-type]
    assert first != second


class TestLogSelection:
    """ESE-003: the logs are chosen by their headers."""

    def test_a_missing_generation_between_the_required_ones_means_no_replay(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        (directory / "Ese00008.log").unlink()
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "the required log generation 8 is missing"
        assert not (tmp_path / "work" / "Db.edb").exists()

    def test_a_log_of_another_signature_is_not_used(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        foreign = _unpack("insert", tmp_path / "foreign")
        shutil.copyfile(foreign / "Ese00001.log", directory / "Ese00008.log")  # in the place of the log it must not take
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "the required log generation 8 is missing"

    def test_a_generation_after_a_missing_one_is_left_out_with_a_note(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        later = bytearray((directory / "Ese.log").read_bytes())
        struct.pack_into("<I", later, 4, 12)  # a log of the series that follows a missing generation 11
        struct.pack_into("<I", later, 0, logfile._old_format_checksum(bytes(later[:4096])))  # noqa: SLF001
        (directory / "Ese00012.log").write_bytes(later)
        outcome = _replay(directory, tmp_path)
        assert outcome.reason is None
        assert outcome.path is not None
        assert outcome.unused == "generations 12 to 12 follow a missing generation 11"
        assert rows(outcome.path) == _expected("update")["Db.edb"]["rows"]

    def test_a_required_log_that_ends_early_is_not_bridged_into_the_later_ones(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        first = directory / "Ese00007.log"
        data = first.read_bytes()
        header = logfile.read_header(data)
        assert header is not None
        first.write_bytes(data[: header.header_sectors * header.sector_size])  # the header only: its segments are lost
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "the log generation 7 ends before its last segment, and later generations follow it"
        assert not list((tmp_path / "work").glob("*"))

    def test_a_log_after_the_required_one_that_ends_early_stops_the_series_with_a_note(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        data = bytearray((directory / "Db.edb").read_bytes())
        struct.pack_into("<ii", data, 296, 7, 7)  # the database needs generation 7 only
        (directory / "Db.edb").write_bytes(data)
        eighth = directory / "Ese00008.log"
        log = eighth.read_bytes()
        header = logfile.read_header(log)
        assert header is not None
        eighth.write_bytes(log[: (header.header_sectors + 3) * header.sector_size])
        header_of_database = database.read_header(bytes(data[:4096]))
        assert header_of_database is not None
        chosen, reason, note = ese_replay._selected_logs(directory / "Db.edb", header_of_database)  # noqa: SLF001
        assert reason is None
        assert [log_header.generation for log_header, _ in chosen] == [7, 8]
        assert note == "generations 9 to 10 follow the incomplete generation 8"

    @staticmethod
    def _declare_geometry(path: Path, *, sector_size: int | None = None, header_sectors: int | None = None, file_sectors: int | None = None) -> None:
        """Rewrite the geometry a log header declares, keeping the header's own checksum valid so only the geometry is wrong."""
        data = bytearray(path.read_bytes())
        current = list(struct.unpack_from("<HHH", data, 8))
        new = [value if value is not None else old for value, old in zip((sector_size, header_sectors, file_sectors), current, strict=True)]
        struct.pack_into("<HHH", data, 8, *new)
        struct.pack_into("<I", data, 0, logfile._old_format_checksum(bytes(data[:4096])))  # noqa: SLF001
        path.write_bytes(data)

    @pytest.mark.parametrize(
        "geometry",
        [{"sector_size": 0}, {"sector_size": 513}, {"sector_size": 8192}, {"header_sectors": 0}, {"file_sectors": 1}],
        ids=["zero-sector", "not-a-power-of-two", "too-large-sector", "no-header-sectors", "no-room-for-a-segment"],
    )
    def test_a_log_with_an_impossible_geometry_is_an_unreadable_log_whatever_follows_it(self, tmp_path: Path, geometry: dict[str, int]) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        self._declare_geometry(directory / "Ese00008.log", **geometry)  # a required generation, and later generations follow it
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "the required log generation 8 is missing"
        assert not list((tmp_path / "work").glob("*"))

    def test_the_last_log_with_an_impossible_geometry_is_unreadable_too(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        self._declare_geometry(directory / "Ese.log", sector_size=0)  # generation 10, the last one, which the database requires
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "the required log generation 10 is missing"

    def test_a_log_after_the_required_ones_with_an_impossible_geometry_is_left_out(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        data = bytearray((directory / "Db.edb").read_bytes())
        struct.pack_into("<ii", data, 296, 7, 7)  # the database needs generation 7 only
        for start in (0, 4096):  # the database header and its shadow, each with its checksum made again
            struct.pack_into("<I", data, start, database._header_checksum(bytes(data[start : start + 4096])))  # noqa: SLF001
        (directory / "Db.edb").write_bytes(data)
        self._declare_geometry(directory / "Ese.log", sector_size=0)  # generation 10
        outcome = _replay(directory, tmp_path)
        assert outcome.reason is None, outcome.reason
        assert outcome.path is not None

    def test_a_log_series_with_a_missing_middle_and_valid_geometry_is_unchanged(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        (directory / "Ese00008.log").unlink()
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "the required log generation 8 is missing"

    @pytest.mark.parametrize(
        ("removed", "missing"),
        [("Ese00007.log", 7), ("Ese00008.log", 8), ("Ese.log", 10)],
        ids=["first-of-the-range", "middle", "last-of-the-range"],
    )
    def test_the_first_missing_required_generation_is_the_reason(self, tmp_path: Path, removed: str, missing: int) -> None:
        directory = _unpack("update", tmp_path / "evidence")  # the database requires generations 7 to 10
        (directory / removed).unlink()
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == f"the required log generation {missing} is missing"

    def test_the_first_missing_generation_is_found_without_visiting_the_declared_range(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        data = bytearray((directory / "Db.edb").read_bytes())
        struct.pack_into("<ii", data, 296, 7, 3_000_000)  # the database declares generations 7 to 3,000,000; logs 7 to 10 exist
        (directory / "Db.edb").write_bytes(data)
        header = database.read_header(bytes(data[:4096]))
        assert header is not None
        tracemalloc.start()
        try:
            chosen, reason, note = ese_replay._selected_logs(directory / "Db.edb", header)  # noqa: SLF001
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert (chosen, note) == ([], None)
        assert reason == "the required log generation 11 is missing"
        # The four logs read (65536 bytes each) are what is held; a list of the 3 million absent generations (about 25 MB) would be far past this.
        assert peak < 2_000_000  # noqa: PLR2004

    def test_reserved_logs_checkpoints_and_unreadable_logs_are_not_used(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        (directory / "Eseres00001.jrs").write_bytes(b"\0" * 4096)
        (directory / "Ese.chk").write_bytes(b"\0" * 8192)
        (directory / "Esetmp.log").write_bytes(b"\xff" * 4096)
        (directory / "Junk.log").write_bytes(b"not a log")
        outcome = _replay(directory, tmp_path)
        assert outcome.reason is None
        assert outcome.path is not None
        assert rows(outcome.path) == _expected("update")["Db.edb"]["rows"]

    def _last_log(self, tmp_path: Path) -> tuple[Path, bytearray, logfile.LogHeader, int]:
        """The ``update`` scenario's last log, its header and the byte offset of its last segment (the fixture ends with its spare)."""
        directory = _unpack("update", tmp_path / "evidence")
        last = directory / "Ese.log"
        data = bytearray(last.read_bytes())
        header = logfile.read_header(bytes(data))
        assert header is not None
        written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
        tail = (header.header_sectors + written - 1) * header.sector_size
        spare = data[tail + header.sector_size : tail + 2 * header.sector_size]
        assert spare == data[tail : tail + header.sector_size]  # the fixture's last segment is followed by an identical spare
        return last, data, header, tail

    def test_a_spare_sector_stands_in_for_a_damaged_primary(self, tmp_path: Path) -> None:
        last, data, header, tail = self._last_log(tmp_path)
        written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
        data[tail + 100] ^= 1  # one byte of the primary's body: its checksum no longer matches, the spare's does
        last.write_bytes(data)
        assert len(logfile._valid_segments(bytes(data), header)) == written  # noqa: SLF001
        outcome = _replay(last.parent, tmp_path)
        assert outcome.reason is None, outcome.reason
        assert outcome.path is not None
        # Nothing is lost: the rows are those of the unharmed log (expected.json), not of the cut one.
        expected = _expected("update")["Db.edb"]
        assert rows(outcome.path) == expected["rows"]
        assert digest(outcome.path) == expected["nodes"]

    def test_a_spare_is_not_taken_as_a_segment_when_the_primary_is_sound(self, tmp_path: Path) -> None:
        _, data, header, tail = self._last_log(tmp_path)
        written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
        data[tail + header.sector_size + 100] ^= 1  # the primary stands, only its spare is damaged
        assert len(logfile._valid_segments(bytes(data), header)) == written  # noqa: SLF001

    def test_a_damaged_tail_of_the_last_log_is_its_end(self, tmp_path: Path) -> None:
        last, data, header, tail = self._last_log(tmp_path)
        written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
        data[tail : tail + 2 * header.sector_size] = bytes(2 * header.sector_size)  # the primary and its spare
        last.write_bytes(data)
        assert len(logfile._valid_segments(bytes(data), header)) == written - 1  # noqa: SLF001
        outcome = _replay(last.parent, tmp_path)
        assert outcome.reason is None, outcome.reason
        assert outcome.path is not None
        # The cut takes the commit of the last transactions, which esentutl /r then undoes (expected_cut.json).
        expected = json.loads((FIXTURES / "update" / "expected_cut.json").read_text(encoding="utf-8"))["Db.edb"]
        assert rows(outcome.path) == expected["rows"]
        assert digest(outcome.path) == expected["nodes"]

    def test_a_spare_that_is_numbered_as_another_segment_is_not_the_primary_s(self, tmp_path: Path) -> None:
        _, data, header, tail = self._last_log(tmp_path)
        written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
        data[tail : tail + header.sector_size] = bytes(header.sector_size)
        number = header.header_sectors + written  # the spare's own sector number, not the primary's
        _fix_checksum(data, header.sector_size, number)
        assert len(logfile._valid_segments(bytes(data), header)) == written - 1  # noqa: SLF001

    def test_two_flips_that_cancel_in_the_xor_do_not_pass_the_checksum(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        last = directory / "Ese.log"
        data = bytearray(last.read_bytes())
        header = logfile.read_header(bytes(data))
        assert header is not None
        offset = (header.header_sectors + 1) * header.sector_size + 100
        data[offset] ^= 1  # two flips in different words: the XOR of the words is as before, the error-correcting code is not
        data[offset + 4] ^= 1
        last.write_bytes(data)
        assert len(logfile._valid_segments(bytes(data), header)) == 1  # noqa: SLF001
        number = header.header_sectors + 1
        segment = bytes(data[number * header.sector_size : (number + 1) * header.sector_size])
        computed = checksum.segment_checksum(segment, number)
        assert computed & 0xFFFFFFFF == struct.unpack_from("<I", segment)[0]  # the lower word, the XOR, still matches
        assert computed != struct.unpack_from("<Q", segment)[0]

    def test_a_flipped_high_word_of_the_checksum_ends_the_log(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        last = directory / "Ese.log"
        data = bytearray(last.read_bytes())
        header = logfile.read_header(bytes(data))
        assert header is not None
        written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
        data[(header.header_sectors + 2) * header.sector_size + 7] ^= 0x80
        assert len(logfile._valid_segments(bytes(data), header)) == 2 < written  # noqa: SLF001, PLR2004

    def test_a_populated_old_format_segment_is_accepted_and_a_damaged_one_is_not(self) -> None:
        segment = bytearray(4096)
        struct.pack_into("<I", segment, 36, 0)  # the new-format flag is clear
        struct.pack_into("<I", segment, 4, 7)  # the segment number sits above the XOR in the checksum field
        struct.pack_into("<I", segment, 8, 0x01020304)
        struct.pack_into("<I", segment, 100, 0xA5A5A5A5)
        low = 0x89ABCDEF ^ 7 ^ 0x01020304 ^ 0xA5A5A5A5  # the seed, and every word but the checksum's own low word
        struct.pack_into("<I", segment, 0, low)
        assert checksum.segment_checksum(bytes(segment), 7) == struct.unpack_from("<Q", segment)[0] == 7 << 32 | low
        segment[200] ^= 1
        assert checksum.segment_checksum(bytes(segment), 7) != struct.unpack_from("<Q", segment)[0]

    def test_a_database_with_no_log_beside_it_is_not_replayed(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        for log in directory.glob("*.log"):
            log.unlink()
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason == "no transaction log of the database's signature lies beside it"


class TestReplayStops:
    """ESE-005: a replay that cannot finish leaves no copy and says why."""

    def test_a_type_that_is_not_applied_stops_it_with_the_type_named(self, tmp_path: Path) -> None:
        directory = _unpack("insert", tmp_path / "evidence")
        patched = False
        for path in sorted(directory.glob("Ese*.log")):
            data = bytearray(path.read_bytes())
            header = logfile.read_header(bytes(data))
            assert header is not None
            for record in logfile.read_records(bytes(data), header):
                if record.record_type == records.INSERT and data[record.segment * header.sector_size + record.offset] == records.INSERT:
                    data[record.segment * header.sector_size + record.offset] = records.FLAG_INSERT
                    _fix_checksum(data, header.sector_size, record.segment)
                    path.write_bytes(data)
                    patched = True
                    break
            if patched:
                break
        assert patched
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason is not None
        assert "FlagInsert" in outcome.reason
        assert not list((tmp_path / "work").glob("*"))

    def test_a_database_of_another_time_stops_it_with_the_page_named(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        data = bytearray((directory / "Db.edb").read_bytes())
        size = database.read_header(bytes(data[:4096])).page_size  # type: ignore[union-attr]
        for offset in range(2 * size, len(data), size):
            struct.pack_into("<Q", data, offset + 8, 1)
        (directory / "Db.edb").write_bytes(data)
        outcome = _replay(directory, tmp_path)
        assert outcome.path is None
        assert outcome.reason is not None
        assert "dbtime of page" in outcome.reason
        assert not list((tmp_path / "work").glob("*"))


class TestOpening:
    """ESE-006, ESE-007: when a database is replayed, and that the evidence is left as it was and no half-made copy is kept."""

    def _open(self, directory: Path, work: Path, stack: ExitStack) -> list[ese.Database]:
        notes = ese.Notes()
        return ese.open_databases(
            [directory / "Db.edb"], directory, stack, notes, invalid_code="E_INVALID", unreadable_code="W_UNREADABLE", shared_dir=work
        )

    def test_a_dirty_database_is_read_from_the_replayed_copy(self, tmp_path: Path) -> None:
        directory = _unpack("rollback", tmp_path / "evidence")
        before = _sha256(directory)
        work = tmp_path / "work"
        with ExitStack() as stack:
            [opened] = self._open(directory, work, stack)
            assert not opened.dirty
            assert opened.dirty_reason == ""
            assert list(work.glob("*/Db.edb"))
        assert list(work.glob("*/replay.json"))  # the copy is kept for the next task
        assert _sha256(directory) == before

    def test_a_damaged_page_the_log_points_into_reads_the_database_as_it_is(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        data = bytearray((directory / "Db.edb").read_bytes())
        size = database.read_header(bytes(data[:4096])).page_size  # type: ignore[union-attr]
        # Every page claims to hold only its external-header tag, whatever the log says it holds.
        for offset in range(2 * size, len(data), size):
            struct.pack_into("<H", data, offset + 34, (struct.unpack_from("<H", data, offset + 34)[0] & 0xF000) | 1)
        (directory / "Db.edb").write_bytes(data)
        before = _sha256(directory)
        work = tmp_path / "work"
        with ExitStack() as stack:
            [opened] = self._open(directory, work, stack)
            assert opened.dirty
            assert opened.dirty_reason
        assert not list(work.glob("*/Db.edb"))  # a replay that stopped leaves no copy, only its decision
        assert _sha256(directory) == before

    def test_a_replay_that_stops_reads_the_database_as_it_is_and_leaves_nothing(self, tmp_path: Path) -> None:
        directory = _unpack("update", tmp_path / "evidence")
        (directory / "Ese00008.log").unlink()
        before = _sha256(directory)
        work = tmp_path / "work"
        with ExitStack() as stack:
            [opened] = self._open(directory, work, stack)
            assert opened.dirty
            assert "missing" in opened.dirty_reason
        assert not list(work.glob("*/Db.edb"))  # a replay that stopped leaves no copy, only its decision
        assert _sha256(directory) == before

    def test_a_clean_database_is_read_as_it_is_with_logs_beside_it(self, tmp_path: Path) -> None:
        directory = _unpack("rollback", tmp_path / "evidence")
        replayed = ese_replay.replay(directory / "Db.edb", tmp_path / "made", "Db.edb")
        assert replayed.path is not None
        clean = tmp_path / "clean"
        _unpack("rollback", clean)
        shutil.copyfile(replayed.path, clean / "Db.edb")
        work = tmp_path / "work"
        with ExitStack() as stack:
            [opened] = self._open(clean, work, stack)
            assert not opened.dirty
            assert opened.logs_unused is None
        assert not work.exists() or not list(work.iterdir())

    def test_a_single_file_is_the_whole_input(self, tmp_path: Path) -> None:
        directory = _unpack("rollback", tmp_path / "evidence")
        notes = ese.Notes()
        with ExitStack() as stack:
            [opened] = ese.open_databases(
                [directory / "Db.edb"], directory / "Db.edb", stack, notes, invalid_code="E_INVALID", unreadable_code="W_UNREADABLE"
            )
            assert opened.dirty
            assert opened.dirty_reason == ese.REASON_FILE_INPUT


def test_the_record_types_are_classified_as_the_implementation_does() -> None:
    """The list of every record type, its class and the fixtures holding it matches ``records.CLASSES`` (ADR-0074, 12章)."""
    listed = json.loads((FIXTURES / "record_types.json").read_text(encoding="utf-8"))["types"]
    assert {int(number): entry["class"] for number, entry in listed.items()} == {number: item.value for number, item in records.CLASSES.items()}
    assert {int(number): entry["name"] for number, entry in listed.items()} == {number: records.NAMES[number] for number in records.CLASSES}
    for entry in listed.values():
        if entry["class"] == records.Class.APPLY:
            assert entry["scenarios"], f"{entry['name']} is applied but no fixture holds it"


def test_a_table_made_only_by_the_log_is_what_esentutl_recovery_gives(tmp_path: Path) -> None:
    """The WebCache fixture (32 KiB pages): ``Container_8`` is only in the log, whose flags for its new root page are 0 (ESE adds the page's formats)."""
    webcache = Path(__file__).parent / "fixtures" / "browser" / "webcache"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "WebCacheV01.dat").write_bytes(lzma.decompress((webcache / "WebCacheV01.dirty.dat.xz").read_bytes()))
    (evidence / "V01.log").write_bytes(lzma.decompress((webcache / "dirty_logs" / "V01.log.xz").read_bytes()))
    expected = json.loads((webcache / "expected.json").read_text(encoding="utf-8"))["WebCacheV01.dat"]
    outcome = _replay(evidence, tmp_path, "WebCacheV01.dat")
    assert outcome.reason is None
    assert outcome.path is not None
    assert rows(outcome.path) == expected["rows"]
    assert digest(outcome.path) == expected["nodes"]
    with outcome.path.open("rb") as handle:
        root = ESE(handle).table("Container_8").root
        assert root.flags & 0x2800 == 0x2800  # NewRecordFormat and NewChecksumFormat, as esentutl /r writes them


def test_a_large_page_database_is_replayed_with_four_checksums_per_changed_page(tmp_path: Path) -> None:
    """F-0080: the 32 KiB WebCache copy holds the header's checksum and the three of ``rgChecksum`` on every page the replay wrote."""
    source = FIXTURES.parent / "browser" / "webcache"
    directory = tmp_path / "evidence"
    directory.mkdir()
    (directory / "WebCacheV01.dat").write_bytes(lzma.decompress((source / "WebCacheV01.dirty.dat.xz").read_bytes()))
    for packed in (source / "dirty_logs").glob("*.xz"):
        (directory / packed.stem).write_bytes(lzma.decompress(packed.read_bytes()))
    before = _sha256(directory)

    outcome = _replay(directory, tmp_path, "WebCacheV01.dat")

    assert outcome.reason is None, outcome.reason
    assert outcome.path is not None
    assert database.read_header(outcome.path.read_bytes()[:4096]).page_size == 32768  # type: ignore[union-attr]  # noqa: PLR2004
    assert _bad_checksums(outcome.path) == []
    assert _sha256(directory) == before


def test_a_damaged_shadow_header_is_replaced_by_a_copy_of_the_valid_database_header(tmp_path: Path) -> None:
    """F-0080: the copy's two headers agree and both are readable even when the original's shadow header lost its magic number."""
    directory = _unpack("update", tmp_path / "evidence")
    data = bytearray((directory / "Db.edb").read_bytes())
    size = database.read_header(bytes(data[:4096])).page_size  # type: ignore[union-attr]
    data[size + 4 : size + 8] = bytes(4)  # the magic of the shadow header
    (directory / "Db.edb").write_bytes(data)
    assert database.read_header(bytes(data[size : size + 4096])) is None

    outcome = _replay(directory, tmp_path)

    assert outcome.path is not None
    copy = outcome.path.read_bytes()
    assert database.read_header(copy[size : size + 4096]) is not None
    assert copy[:size] == copy[size : 2 * size]
    assert _bad_checksums(outcome.path) == []


def test_a_database_header_that_fails_its_checksum_is_not_replayed_from(tmp_path: Path) -> None:
    """F-0080: the signatures and generations come from the header, so a header whose checksum fails is the dirty fallback, not a copy of it."""
    directory = _unpack("update", tmp_path / "evidence")
    data = bytearray((directory / "Db.edb").read_bytes())
    data[24] ^= 0xFF  # one byte of the database signature in the primary header; the shadow header is sound
    (directory / "Db.edb").write_bytes(data)
    before = _sha256(directory)

    outcome = _replay(directory, tmp_path)

    assert outcome.path is None
    assert outcome.reason == "the database header's checksum does not match its contents"
    assert not list((tmp_path / "work").glob("*"))
    assert _sha256(directory) == before


@pytest.mark.parametrize("page_size", [0, 1, 3, 1000, 65536])
def test_a_header_that_declares_a_page_size_the_engine_does_not_use_is_the_fallback(tmp_path: Path, page_size: int) -> None:
    """F-0080: nothing leaks out of ``replay`` for an impossible page size; the outcome says why the database is read as it is."""
    directory = _unpack("update", tmp_path / "evidence")
    data = bytearray((directory / "Db.edb").read_bytes())
    struct.pack_into("<I", data, 236, page_size)
    (directory / "Db.edb").write_bytes(data)

    outcome = _replay(directory, tmp_path)

    assert outcome.path is None
    assert outcome.reason is not None
    assert outcome.reason.startswith(("the database header declares a page size", "the database header's checksum"))
    assert not list((tmp_path / "work").glob("*"))
