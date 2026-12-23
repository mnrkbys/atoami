# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Forensic mode is run once per artifact and its CSVs are shared by the tasks (14章 MPF-007, MPF-008, MPF-009, MPF-010).

MemProcFS is replaced by a stand-in that writes the CSVs a test asks for; what is under test is when it is run, who waits, and what is left behind.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from atoami.cli.artifact_commands import _drop_result_dir
from atoami.config import CapabilityMappingConfig
from atoami.core.case import canonicalize_case_request
from atoami.core.operation_control import bind_current_operation
from atoami.core.scheduler import run_case_schedule
from atoami.runners.memory import memprocfs_share
from atoami.runners.memory.memprocfs_share import (
    ATTEMPT_FILE,
    CSV_DIR,
    LOCK_FILE,
    NEW_CSV_DIR,
    RECORD_FILE,
    SharedCsvs,
    input_identity,
)
from atoami.runners.memory.memprocfs_share import shared_csv_dir as _shared_csv_dir
from tests.test_memprocfs_runner import csv_text, install_fake_memprocfs, memory_dir, rows_of, run_task

# --- the sharing itself ----------------------------------------------------------------------------------------------


def shared_csv_dir(share: Path, *, identity: dict[str, Any], operation_id: str | None, make: Any, memprocfs_version: str | None = "5.19.4") -> Path:  # noqa: ANN401
    """The directory of the shared CSVs, for a venv that says it has ``memprocfs_version``."""
    return shared(share, identity=identity, operation_id=operation_id, make=make, memprocfs_version=memprocfs_version).directory


def shared(share: Path, *, identity: dict[str, Any], operation_id: str | None, make: Any, memprocfs_version: str | None = "5.19.4") -> SharedCsvs:  # noqa: ANN401
    return _shared_csv_dir(share, identity=identity, memprocfs_version=memprocfs_version, operation_id=operation_id, make=make)


def _image(directory: Path, content: bytes = b"image") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "memory.raw"
    path.write_bytes(content)
    return path


def _identity(image: Path, **changes: Any) -> dict[str, Any]:  # noqa: ANN401 -- the keyword arguments of input_identity
    arguments: dict[str, Any] = {"image": image, "page_files": {}, "accept_elastic_license_2_0": False, "yara_libraries": [], "reader_libraries": []}
    return input_identity(**{**arguments, **changes})


def test_an_identity_without_reader_libraries_stays_what_was_recorded_before_them(tmp_path: Path) -> None:
    """Windows, and any venv without them: no new key, so a record made before ADR-0230 is still reused."""
    assert sorted(_identity(_image(tmp_path))) == ["accept_elastic_license_2_0", "forensic_version", "image", "page_files", "yara_libraries"]


class Maker:
    """What ``make`` is: writes ``files`` into the directory it is given, and counts how often it ran."""

    def __init__(self, files: dict[str, str] | None = None, *, fail: Exception | None = None, observe: Any = None) -> None:  # noqa: ANN401
        self.files = {"a.csv": "h\n1\n", "b.csv": "h\n2\n"} if files is None else files
        self.fail = fail
        self.observe = observe
        self.runs = 0
        self._lock = threading.Lock()

    def __call__(self, directory: Path) -> str:
        with self._lock:
            self.runs += 1
        if self.observe is not None:
            self.observe(directory)
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in self.files.items():
            (directory / name).write_text(text, encoding="utf-8", newline="")
        if self.fail is not None:
            raise self.fail
        return "5.19.4"


def _share(tmp_path: Path) -> Path:
    return tmp_path / "artifact" / "_memprocfs"


def test_the_first_task_makes_the_csvs_and_the_record_and_the_next_one_reads_them(tmp_path: Path) -> None:
    image, maker = _image(tmp_path), Maker()
    identity = _identity(image)

    first = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker)
    second = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=maker)

    assert first == second == _share(tmp_path) / CSV_DIR
    assert maker.runs == 1
    assert (first / "a.csv").read_text(encoding="utf-8") == "h\n1\n"
    record = json.loads((_share(tmp_path) / RECORD_FILE).read_text(encoding="utf-8"))
    assert record == {"input": identity, "memprocfs_version": "5.19.4", "operation_id": "op-1", "csv": {"a.csv": 4, "b.csv": 4}}
    assert not (_share(tmp_path) / ATTEMPT_FILE).exists(), "a successful rebuild removes its attempt"
    assert not (_share(tmp_path) / NEW_CSV_DIR).exists()
    assert (_share(tmp_path) / LOCK_FILE).exists(), "the lock's file stays"


def test_tasks_asking_at_once_run_forensic_mode_once_and_all_read_its_csvs(tmp_path: Path) -> None:
    """MPF-007: the threads really contend on the lock (the stand-in is slow enough for the others to be waiting)."""
    image = _image(tmp_path)
    maker = Maker(observe=lambda _directory: time.sleep(0.3))
    identity = _identity(image)
    start = threading.Barrier(6)

    def ask(_index: int) -> tuple[Path, set[str]]:
        start.wait(timeout=10)
        directory = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker)
        return directory, {path.name for path in directory.iterdir()}

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(ask, range(6)))

    assert maker.runs == 1
    assert {directory for directory, _ in results} == {_share(tmp_path) / CSV_DIR}
    assert all(names == {"a.csv", "b.csv"} for _, names in results), "nobody read a half-made directory"


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("yara_libraries", "vmmyara.so"),
        ("yara_libraries", "vmmyara2.so"),
        ("reader_libraries", "libMSCompression.so"),
        ("reader_libraries", "libpdbcrust.so"),
        ("reader_libraries", "libpdbcrust2.so"),
    ],
)
@pytest.mark.parametrize(
    ("before", "after"),
    [(None, b"library"), (b"library", b"another build"), (b"library", None)],
    ids=["added", "replaced", "removed"],
)
def test_adding_replacing_or_removing_a_run_time_library_makes_the_csvs_again(
    tmp_path: Path, key: str, name: str, before: bytes | None, after: bytes | None
) -> None:
    """MPF-008: the CSVs made without the library (no yara.csv, no YR_* detections) are not reused once it is there, and the other way round."""
    image = _image(tmp_path)
    library = tmp_path / name

    def identity(content: bytes | None) -> dict[str, Any]:
        if content is not None:
            library.write_bytes(content)
        return _identity(image, **{key: [] if content is None else [library]})

    first, same, changed = Maker(), Maker(), Maker()
    shared_csv_dir(_share(tmp_path), identity=identity(before), operation_id="op-1", make=first, memprocfs_version="5.19.4")
    shared_csv_dir(_share(tmp_path), identity=identity(before), operation_id="op-2", make=same, memprocfs_version="5.19.4")
    shared_csv_dir(_share(tmp_path), identity=identity(after), operation_id="op-3", make=changed, memprocfs_version="5.19.4")

    assert (first.runs, same.runs, changed.runs) == (1, 0, 1)


@pytest.mark.parametrize(
    "change",
    ["image-size", "image-mtime", "page-file", "version", "license", "procedure"],
)
def test_a_change_in_any_part_of_the_identity_makes_the_csvs_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    """MPF-008: the old record goes first and the new CSVs replace the old ones whole."""
    image = _image(tmp_path)
    shared_csv_dir(_share(tmp_path), identity=_identity(image), operation_id="op-1", make=Maker())

    arguments: dict[str, Any] = {}
    version = "5.19.4"
    if change == "image-size":
        image.write_bytes(b"a longer image")
    elif change == "image-mtime":
        stat = image.stat()
        os.utime(image, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))
    elif change == "page-file":
        arguments["page_files"] = {"-pagefile0": _image(tmp_path / "pf", b"page file")}
    elif change == "version":
        version = "5.20.0"
    elif change == "license":
        arguments["accept_elastic_license_2_0"] = True
    else:
        monkeypatch.setattr(memprocfs_share, "FORENSIC_VERSION", memprocfs_share.FORENSIC_VERSION + 1)
    seen_during: dict[str, bool] = {}
    changed = Maker(
        {"c.csv": "h\n3\n"},
        observe=lambda directory: seen_during.update(record=(_share(tmp_path) / RECORD_FILE).exists(), new=directory.name == NEW_CSV_DIR),
    )
    identity = _identity(image, **arguments)

    directory = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=changed, memprocfs_version=version)

    assert changed.runs == 1
    assert seen_during == {"record": False, "new": True}, "the record is gone and the CSVs are written to csv.new before anything is replaced"
    assert sorted(path.name for path in directory.iterdir()) == ["c.csv"]
    assert json.loads((_share(tmp_path) / RECORD_FILE).read_text(encoding="utf-8"))["input"] == identity


@pytest.mark.parametrize("damage", ["delete", "truncate", "grow"])
def test_a_listed_csv_that_is_missing_or_has_another_size_makes_the_csvs_again(tmp_path: Path, damage: str) -> None:
    image, maker = _image(tmp_path), Maker()
    identity = _identity(image)
    directory = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker)
    victim = directory / "b.csv"
    if damage == "delete":
        victim.unlink()
    elif damage == "truncate":
        victim.write_text("h\n", encoding="utf-8")
    else:
        victim.write_text("h\n2\nextra\n", encoding="utf-8")

    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=maker)

    assert maker.runs == 2
    assert victim.read_text(encoding="utf-8") == "h\n2\n"


def test_a_csv_the_record_does_not_list_does_not_make_the_record_stale(tmp_path: Path) -> None:
    """The record lists what forensic mode wrote; an optional CSV it did not write is nothing to check."""
    image, maker = _image(tmp_path), Maker({"a.csv": "h\n"})
    identity = _identity(image)
    directory = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker)
    assert not (directory / "yara.csv").exists()

    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=maker)

    assert maker.runs == 1


def test_a_rebuild_that_failed_is_made_again_even_when_the_inputs_go_back_to_what_the_old_csvs_were_made_for(tmp_path: Path) -> None:
    """MPF-008: after a failure part-way there is no record, so the old ``csv/`` is not trusted again."""
    image = _image(tmp_path)
    original = _identity(image)
    shared_csv_dir(_share(tmp_path), identity=original, operation_id="op-1", make=Maker({"a.csv": "old\n"}))

    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        shared_csv_dir(
            _share(tmp_path),
            identity=_identity(image, accept_elastic_license_2_0=True),
            operation_id="op-2",
            make=Maker({"a.csv": "half\n"}, fail=RuntimeError("E_TOOL_EXEC_FAILED: it broke")),
        )
    assert not (_share(tmp_path) / RECORD_FILE).exists()
    assert not (_share(tmp_path) / NEW_CSV_DIR).exists(), "the half-made directory is removed"
    assert (_share(tmp_path) / CSV_DIR / "a.csv").read_text(encoding="utf-8") == "old\n", "the old CSVs are not touched by a failure"

    rebuilt = Maker({"a.csv": "fresh\n"})
    directory = shared_csv_dir(_share(tmp_path), identity=original, operation_id="op-3", make=rebuilt)

    assert rebuilt.runs == 1
    assert (directory / "a.csv").read_text(encoding="utf-8") == "fresh\n"


def test_a_leftover_csv_new_directory_from_a_stopped_rebuild_is_not_mixed_into_the_next(tmp_path: Path) -> None:
    image = _image(tmp_path)
    leftover = _share(tmp_path) / NEW_CSV_DIR
    leftover.mkdir(parents=True)
    (leftover / "stale.csv").write_text("x", encoding="utf-8")

    directory = shared_csv_dir(_share(tmp_path), identity=_identity(image), operation_id="op-1", make=Maker({"a.csv": "h\n"}))

    assert [path.name for path in directory.iterdir()] == ["a.csv"]


# --- failures --------------------------------------------------------------------------------------------------------


def test_the_attempt_is_written_before_forensic_mode_starts(tmp_path: Path) -> None:
    image, seen = _image(tmp_path), {}
    identity = _identity(image)

    def observe(_directory: Path) -> None:
        seen.update(json.loads((_share(tmp_path) / ATTEMPT_FILE).read_text(encoding="utf-8")))

    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-9", make=Maker(observe=observe))

    assert seen == {"input": identity, "operation_id": "op-9"}


def test_a_failure_is_recorded_and_the_other_tasks_of_the_same_operation_fail_with_it_without_running_again(tmp_path: Path) -> None:
    """MPF-009: one run, one attempt; the image that stops every time does not cost a timeout per task."""
    image = _image(tmp_path)
    identity = _identity(image)
    failing = Maker(fail=RuntimeError("E_TOOL_TIMEOUT: memprocfs exceeded 3600 seconds"))

    with pytest.raises(RuntimeError, match=r"^E_TOOL_TIMEOUT: memprocfs exceeded"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=failing)
    attempt = json.loads((_share(tmp_path) / ATTEMPT_FILE).read_text(encoding="utf-8"))
    assert (attempt["operation_id"], attempt["error_code"]) == ("op-1", "E_TOOL_TIMEOUT")

    for _ in range(3):
        with pytest.raises(
            RuntimeError, match=r"^E_TOOL_TIMEOUT: MemProcFS forensic mode already failed in this run, so it was not run again: E_TOOL_TIMEOUT"
        ):
            shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=failing)
    assert failing.runs == 1
    assert not (_share(tmp_path) / RECORD_FILE).exists()


def test_the_next_operation_runs_again_and_a_success_removes_the_attempt(tmp_path: Path) -> None:
    image = _image(tmp_path)
    identity = _identity(image)
    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=Maker(fail=RuntimeError("E_TOOL_EXEC_FAILED: boom")))

    retry = Maker()
    directory = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=retry)

    assert retry.runs == 1
    assert sorted(path.name for path in directory.iterdir()) == ["a.csv", "b.csv"]
    assert not (_share(tmp_path) / ATTEMPT_FILE).exists()


def test_a_failure_for_other_inputs_is_not_shared(tmp_path: Path) -> None:
    image = _image(tmp_path)
    with pytest.raises(RuntimeError):
        shared_csv_dir(_share(tmp_path), identity=_identity(image), operation_id="op-1", make=Maker(fail=RuntimeError("E_TOOL_EXEC_FAILED: boom")))

    other = Maker()
    shared_csv_dir(_share(tmp_path), identity=_identity(image, accept_elastic_license_2_0=True), operation_id="op-1", make=other)

    assert other.runs == 1


def test_without_an_operation_nothing_is_shared_but_the_csvs(tmp_path: Path) -> None:
    """A Runner run outside a bound operation (a test, a direct call) cannot say which tasks belong together."""
    image = _image(tmp_path)
    identity = _identity(image)
    with pytest.raises(RuntimeError):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id=None, make=Maker(fail=RuntimeError("E_TOOL_EXEC_FAILED: boom")))

    again = Maker()
    shared_csv_dir(_share(tmp_path), identity=identity, operation_id=None, make=again)

    assert again.runs == 1


def test_an_attempt_with_no_recorded_failure_fails_the_same_operation_as_a_failed_run(tmp_path: Path) -> None:
    """The worker that was making the CSVs was killed before it could write the failure: E_TOOL_EXEC_FAILED."""
    image = _image(tmp_path)
    identity = _identity(image)
    _share(tmp_path).mkdir(parents=True)
    (_share(tmp_path) / ATTEMPT_FILE).write_text(json.dumps({"input": identity, "operation_id": "op-1"}), encoding="utf-8")
    maker = Maker()

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: MemProcFS forensic mode already failed in this run"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker)
    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=maker)

    assert maker.runs == 1


KILLED_WORKER = """
import sys
import time
from pathlib import Path

from atoami.runners.memory.memprocfs_share import input_identity, shared_csv_dir

share, image, started = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])


def make(directory):
    directory.mkdir(parents=True)
    started.write_text("started")
    time.sleep(600)


identity = input_identity(image=image, page_files={}, accept_elastic_license_2_0=False, yara_libraries=[], reader_libraries=[])
shared_csv_dir(share, identity=identity, memprocfs_version="5.19.4", operation_id="op-1", make=make)
"""


def test_a_worker_killed_while_it_holds_the_lock_fails_its_operation_and_does_not_make_the_next_one_wait(tmp_path: Path) -> None:
    """MPF-009: the OS lock goes with the process; the same operation's other tasks fail, the next operation makes the CSVs."""
    image, script, started = _image(tmp_path), tmp_path / "worker.py", tmp_path / "started.txt"
    script.write_text(KILLED_WORKER, encoding="utf-8")
    holder = subprocess.Popen([sys.executable, str(script), str(_share(tmp_path)), str(image), str(started)], stderr=subprocess.PIPE)  # noqa: S603
    deadline = time.monotonic() + 60
    while not started.exists():
        assert time.monotonic() < deadline, "the worker never reached forensic mode"
        time.sleep(0.05)
    holder.kill()
    holder.communicate()
    assert (_share(tmp_path) / ATTEMPT_FILE).exists()
    assert not (_share(tmp_path) / RECORD_FILE).exists()
    identity = _identity(image)
    maker = Maker()

    began = time.monotonic()
    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker)
    directory = shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=maker)

    assert time.monotonic() - began < 30, "neither waited for the dead worker's lock"
    assert maker.runs == 1
    assert sorted(path.name for path in directory.iterdir()) == ["a.csv", "b.csv"]


def test_a_failure_keeps_its_class_for_the_other_tasks_of_the_operation(tmp_path: Path) -> None:
    """The review's cases: a full disk is not retried by a re-run and a host out of memory is, whichever task reports it."""
    import errno  # noqa: PLC0415

    from atoami.core.failure import classify_runner_failure  # noqa: PLC0415

    for failure, code in (
        (OSError(errno.ENOSPC, "No space left on device"), "E_DISK_FULL"),
        (MemoryError(), "E_RESOURCE_EXHAUSTED"),
        (RuntimeError("E_TOOL_TIMEOUT: memprocfs exceeded 5 seconds"), "E_TOOL_TIMEOUT"),
        (RuntimeError("something odd"), "E_TOOL_EXEC_FAILED"),
    ):
        directory = tmp_path / code
        image = _image(directory)
        identity = _identity(image)
        with pytest.raises(type(failure)):
            shared_csv_dir(_share(directory), identity=identity, operation_id="op-1", make=Maker(fail=failure))

        with pytest.raises(RuntimeError) as raised:
            shared_csv_dir(_share(directory), identity=identity, operation_id="op-1", make=Maker())

        assert classify_runner_failure(str(raised.value))[0] == code
        assert "ran out of memory" not in str(raised.value) or "/" not in str(raised.value).split("(")[-1], (
            "no path of the first failure's file is carried over"
        )


@pytest.mark.parametrize("stage", ["record", "rename"])
def test_a_failure_while_publishing_the_csvs_keeps_its_class_and_leaves_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """The review's case: forensic mode succeeded, writing ``forensic.json`` (or renaming ``csv.new``) hit a full disk."""
    import errno  # noqa: PLC0415

    image = _image(tmp_path)
    identity = _identity(image)
    full = OSError(errno.ENOSPC, "No space left on device")
    real_write = memprocfs_share._write_json  # noqa: SLF001
    real_rename = Path.rename

    def write(path: Path, document: dict[str, Any]) -> None:
        if stage == "record" and path.name == RECORD_FILE:
            raise full
        real_write(path, document)

    def rename(self: Path, target: Path) -> Path:
        if stage == "rename" and self.name == NEW_CSV_DIR:
            raise full
        return real_rename(self, target)

    monkeypatch.setattr(memprocfs_share, "_write_json", write)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(OSError, match="No space left"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=Maker())
    assert not (_share(tmp_path) / RECORD_FILE).exists()

    with pytest.raises(RuntimeError, match=r"^E_DISK_FULL: MemProcFS forensic mode already failed in this run"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=Maker())


def test_a_failure_that_cannot_even_be_recorded_is_still_the_one_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import errno  # noqa: PLC0415

    image = _image(tmp_path)
    identity = _identity(image)
    real_write = memprocfs_share._write_json  # noqa: SLF001
    writes: list[str] = []

    def write(path: Path, document: dict[str, Any]) -> None:
        writes.append(path.name)
        if len(writes) > 1:  # the attempt written before forensic mode is the first
            raise OSError(errno.ENOSPC, "No space left on device")
        real_write(path, document)

    monkeypatch.setattr(memprocfs_share, "_write_json", write)

    with pytest.raises(RuntimeError, match="the original failure"):
        shared_csv_dir(
            _share(tmp_path), identity=identity, operation_id="op-1", make=Maker(fail=RuntimeError("E_TOOL_TIMEOUT: the original failure"))
        )
    monkeypatch.setattr(memprocfs_share, "_write_json", real_write)

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: MemProcFS forensic mode already failed in this run"):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=Maker())


def test_only_the_csvs_the_record_lists_are_given_to_the_tasks(tmp_path: Path) -> None:
    """The review's case: a file in csv/ that this run did not write (yara.csv without the license) is not read as evidence."""
    image = _image(tmp_path)
    identity = _identity(image)
    first = shared(_share(tmp_path), identity=identity, operation_id="op-1", make=Maker({"net.csv": "h\n"}))
    (first.directory / "yara.csv").write_text("h\nstale\n", encoding="utf-8")

    again = shared(_share(tmp_path), identity=identity, operation_id="op-2", make=Maker())

    assert again.names == frozenset({"net.csv"})
    assert (again.directory / "yara.csv").exists(), "the file is there; it is not listed, so it is not read"


def test_a_version_that_could_not_be_asked_is_not_taken_for_the_recorded_one(tmp_path: Path) -> None:
    """The review's case: the record names the version the driver reported, and one task failing to ask does not rewrite it as null."""
    image = _image(tmp_path)
    identity = _identity(image)
    maker = Maker()

    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker, memprocfs_version=None)
    assert json.loads((_share(tmp_path) / RECORD_FILE).read_text(encoding="utf-8"))["memprocfs_version"] == "5.19.4"
    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker, memprocfs_version="5.19.4")
    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=maker, memprocfs_version=None)
    assert maker.runs == 1, "within the operation that made them, a task that cannot ask reads them all the same"

    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-2", make=maker, memprocfs_version=None)
    assert maker.runs == 2, "in another operation an unknown version is no evidence that the package is the one that made them"
    shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-3", make=maker, memprocfs_version="5.19.4")
    assert maker.runs == 2


def test_a_failed_attempt_is_shared_whether_or_not_a_task_could_ask_the_version(tmp_path: Path) -> None:
    image = _image(tmp_path)
    identity = _identity(image)
    failing = Maker(fail=RuntimeError("E_TOOL_EXEC_FAILED: boom"))
    with pytest.raises(RuntimeError):
        shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=failing, memprocfs_version=None)

    for version in (None, "5.19.4"):
        with pytest.raises(RuntimeError, match="already failed in this run"):
            shared_csv_dir(_share(tmp_path), identity=identity, operation_id="op-1", make=failing, memprocfs_version=version)

    assert failing.runs == 1


# --- the tasks of a run ----------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _unbind_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    """``bind_current_operation`` sets the process environment; give it back when the test ends."""
    monkeypatch.delenv("ATOAMI_OPERATION_ID", raising=False)
    monkeypatch.delenv("ATOAMI_CASE_DIR", raising=False)


def test_two_capabilities_of_one_artifact_run_forensic_mode_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [{"PID": "1"}]), "process": csv_text("process", [{"PID": "2"}])}, launches=launches)

    _, net_db = run_task(tmp_path, "mpfs_net")
    ctx, process_db = run_task(tmp_path, "mpfs_process")

    assert len(launches) == 1
    assert rows_of(net_db, "SELECT pid FROM records") == [(1,)]
    assert rows_of(process_db, "SELECT pid FROM mpfs_rows") == [(2,)]
    share = tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001" / "_memprocfs"
    assert sorted(path.name for path in (share / CSV_DIR).iterdir()) == ["net.csv", "process.csv"]
    assert ctx.raw_output_paths == ["raw/memprocfs/process.csv"]
    assert not (share / "report.json").exists()
    assert not list((share.parent / "mpfs_net").glob("memprocfs-*")), "no per-task working directory"


def test_a_csv_in_the_shared_directory_that_the_record_does_not_list_is_not_read_by_a_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review's case: yara.csv left in csv/ is not a result of this run, so mpfs_yara is empty and records no raw file."""
    memory_dir(tmp_path)
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])}, launches=launches)
    run_task(tmp_path, "mpfs_net")
    share = tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001" / "_memprocfs"
    (share / CSV_DIR / "yara.csv").write_text(csv_text("yara", [{"MatchIndex": "1"}]), encoding="utf-8")

    ctx, db = run_task(tmp_path, "mpfs_yara")

    assert len(launches) == 1
    assert ctx.raw_output_paths == []
    assert rows_of(db, "SELECT COUNT(*) FROM records") == [(0,)]


def test_tasks_of_one_run_share_a_failure_and_the_next_run_tries_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {}, launches=launches, exit_code=1, stderr=b"forensic mode exploded")
    case_dir = tmp_path / "cases" / "IR-1"
    bind_current_operation(case_dir=case_dir, operation_id="run-1")

    for capability in ("mpfs_net", "mpfs_process", "mpfs_handles"):
        with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED"):
            run_task(tmp_path, capability)
    assert len(launches) == 1, "the other tasks failed without starting it again"

    bind_current_operation(case_dir=case_dir, operation_id="run-2")
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])}, launches=launches)
    run_task(tmp_path, "mpfs_net")

    assert len(launches) == 2


def test_a_required_csv_the_driver_does_not_deliver_fails_the_tasks_and_leaves_no_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    memory_dir(tmp_path)
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [])}, exit_code=1, stderr=b"forensic mode did not write process.csv")
    bind_current_operation(case_dir=tmp_path / "cases" / "IR-1", operation_id="run-1")

    with pytest.raises(RuntimeError, match=r"did not write process\.csv"):
        run_task(tmp_path, "mpfs_net")

    share = tmp_path / "cases" / "IR-1" / "HOST-1" / "memory_dir-001" / "_memprocfs"
    assert not (share / RECORD_FILE).exists()
    assert json.loads((share / ATTEMPT_FILE).read_text(encoding="utf-8"))["error_code"] == "E_TOOL_EXEC_FAILED"


# --- MPF-010: the result records and the removal ---------------------------------------------------------------------


def _mapping() -> CapabilityMappingConfig:
    runner = "atoami.runners.memory.memprocfs.MemProcFSRunner"
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                name: {"artifact_types": ["memory_dir"], "runners": [{"class": runner, "os": ["windows"], "enabled": True}]}
                for name in ("mpfs_net", "mpfs_process", "mpfs_prefetch")
            }
        }
    )


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_run_records_each_tasks_copy_as_its_raw_output_skips_them_next_time_and_the_artifact_removal_takes_the_share_along(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_id = "IR-MPFS-10"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    memory = memory_dir(tmp_path)
    manifest = canonicalize_case_request(
        {
            "schema_version": "1.0",
            "case_id": case_id,
            "name": case_id,
            "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": [{"artifact_id": "mem-001", "type": "memory_dir", "path": str(memory)}]}],
        },
        creation_operation_id="op-create",
    )
    launches: list[list[str]] = []
    install_fake_memprocfs(monkeypatch, {"net": csv_text("net", [{"PID": "1"}]), "process": csv_text("process", [{"PID": "2"}])}, launches=launches)
    venv_python = tmp_path / "venv-python"
    venv_python.write_text("", encoding="utf-8")

    def run(**extra: Any) -> None:  # noqa: ANN401 -- run_case_schedule's own keyword arguments
        run_case_schedule(
            case_id=case_id,
            case_dir=case_dir,
            case_manifest=manifest,
            capability_mapping=_mapping(),
            tool_paths={"memprocfs": venv_python},
            export_normalized_json=False,
            **extra,
        )

    run()

    artifact_dir = case_dir / "host-1" / "mem-001"
    for capability, raw in (("mpfs_net", ["raw/memprocfs/net.csv"]), ("mpfs_process", ["raw/memprocfs/process.csv"]), ("mpfs_prefetch", [])):
        meta = json.loads((artifact_dir / capability / "_meta.json").read_text(encoding="utf-8"))
        [runner] = meta["runners"]
        assert (runner["status"], runner["raw_output_paths"], runner["tool_version"]) == ("completed", raw, "5.19.4"), capability
        for relative in raw:
            assert (artifact_dir / capability / relative).is_file()
    assert len(launches) == 1, "three tasks, one forensic mode"
    assert (artifact_dir / "_memprocfs" / RECORD_FILE).is_file()

    run()
    assert len(launches) == 1, "the next differential run skips the completed tasks"

    run(force=True)
    assert len(launches) == 1, "even a forced run reuses forensic mode while the inputs are the same"

    _drop_result_dir(case_dir, "host-1", "mem-001")
    assert not artifact_dir.exists(), "the share goes with the artifact's results"
