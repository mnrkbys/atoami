# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""One replay of an ESE database's logs, shared by the tasks and runs that read it (ESE-008 to ESE-010; docs/design/14-quality-and-ops.md 14.18, ADR-0080)."""

from __future__ import annotations

import errno
import json
import os
import shutil
import struct
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from atoami.runners import ese, ese_replay
from atoami.runners.ese_replay import logfile
from tests.ese_oracle import rows
from tests.test_ese_replay import _bad_checksums, _expected, _unpack

WORKER = """
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from atoami.runners import ese, ese_replay

evidence, shared, mode, marker = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])
real = ese_replay.replay


def replay(original, directory, name):
    with marker.open("a") as handle:
        handle.write("replayed\\n")
    if mode == "hang":
        (directory / name).write_bytes(b"partial")
        time.sleep(600)
    time.sleep(0.5)
    return real(original, directory, name)


ese_replay.replay = replay
with ExitStack() as stack:
    [opened] = ese.open_databases(
        [evidence / "Db.edb"], evidence, stack, ese.Notes(), invalid_code="E_INVALID", unreadable_code="W_UNREADABLE", shared_dir=shared
    )
    print(f"dirty={opened.dirty}")
"""


def _open(evidence: Path, shared: Path) -> ese.Database:
    with ExitStack() as stack:
        [opened] = ese.open_databases(
            [evidence / "Db.edb"], evidence, stack, ese.Notes(), invalid_code="E_INVALID", unreadable_code="W_UNREADABLE", shared_dir=shared
        )
        return opened


def _count_replays(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []
    real = ese_replay.replay

    def spy(original: Path, directory: Path, name: str) -> ese_replay.Outcome:
        calls.append(original)
        return real(original, directory, name)

    monkeypatch.setattr(ese_replay, "replay", spy)
    return calls


def _copies(shared: Path) -> list[Path]:
    return sorted(shared.glob("*/Db.edb"))


def test_a_replay_is_made_once_for_every_task_and_run_that_reads_the_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ESE-008: the later reads use the copy and the decision the first one made."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    calls = _count_replays(monkeypatch)

    first, second, third = (_open(evidence, shared) for _ in range(3))

    assert len(calls) == 1
    assert len(_copies(shared)) == 1
    assert [item.dirty for item in (first, second, third)] == [False, False, False]
    assert {item.logs_unused for item in (first, second, third)} == {None}


def test_a_database_that_is_not_replayed_has_its_reason_decided_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ESE-008: the decision not to replay is shared too, with the same reason."""
    evidence, shared = _unpack("update", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    (evidence / "Ese00008.log").unlink()
    calls = _count_replays(monkeypatch)

    first, second = _open(evidence, shared), _open(evidence, shared)

    assert len(calls) == 1
    assert first.dirty
    assert "missing" in first.dirty_reason
    assert second.dirty_reason == first.dirty_reason
    assert not _copies(shared)


def _touch_the_log(evidence: Path) -> None:
    log = next(evidence.glob("*.log"))
    stat = log.stat()
    os.utime(log, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def _add_a_log(evidence: Path) -> None:
    log = next(evidence.glob("*.log"))
    (evidence / "Unrelated.log").write_bytes(log.read_bytes()[:512])


def _touch_the_database(evidence: Path) -> None:
    database = evidence / "Db.edb"
    stat = database.stat()
    os.utime(database, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def _grow_the_log(evidence: Path) -> None:
    with next(evidence.glob("*.log")).open("ab") as handle:
        handle.write(b"\0")


@pytest.mark.parametrize("change", [_touch_the_log, _add_a_log, _touch_the_database, _grow_the_log], ids=lambda change: change.__name__[1:])
def test_a_changed_input_is_replayed_again_and_the_old_copy_does_not_stay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: object) -> None:
    """ESE-009: a change to the database or to any log beside it invalidates the record."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    calls = _count_replays(monkeypatch)
    _open(evidence, shared)
    [old] = _copies(shared)

    change(evidence)  # type: ignore[operator]
    opened = _open(evidence, shared)

    assert len(calls) == 2
    assert not opened.dirty
    assert _copies(shared) == [old]


def test_a_new_replay_version_is_replayed_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ESE-009: the version of the replay is part of the record."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    calls = _count_replays(monkeypatch)
    _open(evidence, shared)

    monkeypatch.setattr(ese, "REPLAY_VERSION", ese.REPLAY_VERSION + 1)
    _open(evidence, shared)

    assert len(calls) == 2
    assert len(_copies(shared)) == 1


def test_a_replay_that_becomes_impossible_leaves_no_old_copy(tmp_path: Path) -> None:
    """ESE-009: the copy of the earlier input is removed even when the new input is not replayed."""
    evidence, shared = _unpack("update", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    assert not _open(evidence, shared).dirty
    assert len(_copies(shared)) == 1

    (evidence / "Ese00008.log").unlink()
    opened = _open(evidence, shared)

    assert opened.dirty
    assert not _copies(shared)


def _start(script: Path, evidence: Path, shared: Path, mode: str, marker: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 -- the interpreter running this test and a script of this test
        [sys.executable, str(script), str(evidence), str(shared), mode, str(marker)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_two_processes_asking_at_once_replay_once(tmp_path: Path) -> None:
    """ESE-010: the second waits for the lock, then reads what the first made."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    script, marker = tmp_path / "worker.py", tmp_path / "replays.txt"
    script.write_text(WORKER, encoding="utf-8")

    processes = [_start(script, evidence, shared, "run", marker) for _ in range(2)]
    results = [process.communicate(timeout=120) for process in processes]

    assert [process.returncode for process in processes] == [0, 0], results
    assert [out.strip() for out, _ in results] == ["dirty=False", "dirty=False"]
    assert marker.read_text(encoding="utf-8").count("replayed") == 1


def test_a_task_killed_while_it_holds_the_lock_does_not_make_the_next_one_wait(tmp_path: Path) -> None:
    """ESE-010: the OS lets go of the lock with the process, and the half-made copy is not read."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    script, marker = tmp_path / "worker.py", tmp_path / "replays.txt"
    script.write_text(WORKER, encoding="utf-8")

    holder = _start(script, evidence, shared, "hang", marker)
    deadline = time.monotonic() + 60
    while not marker.exists() or not list(shared.glob("*/Db.edb")):
        assert time.monotonic() < deadline, "the first task never reached the replay"
        time.sleep(0.05)
    holder.kill()
    holder.communicate()
    assert not list(shared.glob("*/replay.json"))

    follower = _start(script, evidence, shared, "run", tmp_path / "second.txt")
    out, err = follower.communicate(timeout=60)

    assert follower.returncode == 0, err
    assert out.strip() == "dirty=False"
    assert not _open(evidence, shared).dirty
    assert len(_copies(shared)) == 1


def test_a_failure_to_write_is_not_recorded_and_the_next_task_replays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ESE-008: a full disk is not a decision about the input; once it is cured the database is replayed."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    real_copy = shutil.copyfile
    monkeypatch.setattr(shutil, "copyfile", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))

    failed = _open(evidence, shared)

    assert failed.dirty
    assert "No space left" in failed.dirty_reason
    assert not list(shared.glob("*/replay.json"))
    assert not _copies(shared)

    monkeypatch.setattr(shutil, "copyfile", real_copy)
    assert not _open(evidence, shared).dirty
    assert len(_copies(shared)) == 1


def test_a_log_that_cannot_be_read_is_not_recorded_as_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ESE-008: an I/O error on a log is not a decision about the input; once it is cured the database is replayed."""
    evidence, shared = _unpack("rollback", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    real_read = Path.read_bytes

    def failing(self: Path) -> bytes:
        if self.suffix == ".log":
            raise OSError(errno.EIO, "Input/output error")
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", failing)
    failed = _open(evidence, shared)

    assert failed.dirty
    assert "cannot be read" in failed.dirty_reason
    assert not list(shared.glob("*/replay.json"))

    monkeypatch.setattr(Path, "read_bytes", real_read)
    assert not _open(evidence, shared).dirty
    assert len(_copies(shared)) == 1


def test_a_record_of_the_previous_replay_version_is_not_reused_and_the_rows_are_recovered(tmp_path: Path) -> None:
    """ESE-009: a copy the replay before the spare-sector fix cut short (F-0074) is replaced, not read, once the version has moved on."""
    evidence, shared = _unpack("update", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    log = evidence / "Ese.log"
    data = bytearray(log.read_bytes())
    header = logfile.read_header(bytes(data))
    assert header is not None
    written = len(logfile._valid_segments(bytes(data), header))  # noqa: SLF001
    data[(header.header_sectors + written - 1) * header.sector_size + 100] ^= 1  # a damaged primary with a valid spare
    log.write_bytes(data)
    _open(evidence, shared)
    [copy] = _copies(shared)
    record = copy.parent / ese.RECORD_FILE
    stale = json.loads(record.read_text(encoding="utf-8"))
    assert stale["input"]["version"] == ese.REPLAY_VERSION > 2  # noqa: PLR2004
    stale["input"]["version"] = 2
    record.write_text(json.dumps(stale), encoding="utf-8")
    copy.write_bytes(b"the copy an earlier replay left")

    opened = _open(evidence, shared)

    assert not opened.dirty
    assert rows(_copies(shared)[0]) == _expected("update")["Db.edb"]["rows"]


def test_a_log_with_an_impossible_geometry_makes_the_database_read_as_it_is_not_fail_the_open(tmp_path: Path) -> None:
    """F-0077: the fallback to the dirty database holds when a later generation follows the log with the bad sector size."""
    evidence, shared = _unpack("update", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    log = evidence / "Ese00008.log"
    data = bytearray(log.read_bytes())
    struct.pack_into("<H", data, 8, 0)  # the sector size
    struct.pack_into("<I", data, 0, logfile._old_format_checksum(bytes(data[:4096])))  # noqa: SLF001
    log.write_bytes(data)

    opened = _open(evidence, shared)

    assert opened.dirty
    assert "generation 8 is missing" in opened.dirty_reason
    assert not _copies(shared)


def test_a_replay_recorded_before_the_geometry_check_is_not_reused_for_a_log_it_would_now_refuse(tmp_path: Path) -> None:
    """ESE-009, F-0077: the old replay applied a log whose file holds no more sectors than its header; the record of that run must go."""
    evidence, shared = _unpack("update", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    log = evidence / "Ese00008.log"
    data = bytearray(log.read_bytes())
    stat = log.stat()
    struct.pack_into("<H", data, 12, 1)  # file_sectors = header_sectors: a geometry the check refuses
    struct.pack_into("<I", data, 0, logfile._old_format_checksum(bytes(data[:4096])))  # noqa: SLF001
    log.write_bytes(data)
    os.utime(log, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    # What the replay before the check left: the copy of a replay that applied this log, recorded under the earlier version.
    unmodified = _unpack("update", tmp_path / "unmodified")
    _open(unmodified, shared)
    [copy] = _copies(shared)
    record = copy.parent / ese.RECORD_FILE
    stale = json.loads(record.read_text(encoding="utf-8"))
    stale["input"] = {**ese._input_identity(evidence / "Db.edb", "Db.edb"), "version": 2}  # noqa: SLF001
    record.write_text(json.dumps(stale), encoding="utf-8")

    opened = _open(evidence, shared)

    assert opened.dirty
    assert "generation 8 is missing" in opened.dirty_reason
    assert not _copies(shared)


def test_a_copy_recorded_by_the_previous_replay_version_is_made_again_with_valid_checksums(tmp_path: Path) -> None:
    """ESE-009, F-0080: a copy of the earlier replay (zero page checksums, headers that disagree) is not reused once the version has moved on."""
    evidence, shared = _unpack("update", tmp_path / "evidence"), tmp_path / "out" / ese.SHARED_DIR
    _open(evidence, shared)
    [copy] = _copies(shared)
    record = copy.parent / ese.RECORD_FILE
    stale = json.loads(record.read_text(encoding="utf-8"))
    assert stale["input"]["version"] == ese.REPLAY_VERSION > 2  # noqa: PLR2004
    stale["input"]["version"] = 2
    record.write_text(json.dumps(stale), encoding="utf-8")
    copy.write_bytes(b"\0" * copy.stat().st_size)  # what the earlier version left cannot be told from this by the record

    opened = _open(evidence, shared)

    assert not opened.dirty
    assert _bad_checksums(_copies(shared)[0]) == []
