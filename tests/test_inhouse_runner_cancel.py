# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""CIR-001 to CIR-009: a running in-house runner observes the cancellation request (docs/design/08, ADR-0163).

The requests are real: a request file is created for the bound operation, as ``cancel`` does.
"""

# ruff: noqa: S101, SLF001

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import operation_control
from atoami.core.failure import classify_runner_failure
from atoami.core.operation_control import OperationCanceledError, bind_current_operation, raise_if_canceled, request_cancel
from atoami.runners.appcompat.recentfilecache import RecentFileCacheRunner
from atoami.runners.base import RunContext
from atoami.runners.disk import mft_reader, usn_record
from atoami.runners.disk.ntfs_logfile.lfs import LogFile
from atoami.runners.ese_replay import engine as ese_engine
from atoami.runners.ese_replay import replay
from atoami.runners.evtx.hayabusa import HayabusaRunner
from atoami.runners.prefetch import scca
from atoami.runners.prefetch._scca_reader import parse_prefetch
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.runners.recycle_bin.recycle_bin import RecycleBinRunner
from atoami.runners.registry.shellbags import ShellBagRunner
from atoami.runners.wmi import _cim_reader
from atoami.vocabulary import ArtifactType
from tests.hayabusa_support import write_verbose
from tests.synthetic_prefetch import build
from tests.test_scca_prefetch_runner import _sample
from tests.test_scheduler import (
    HAYABUSA_ONE_RECORD,
    HAYABUSA_TOOL_PATHS,
    _build_manifest,
    _hayabusa_runner_meta,
    run_case_schedule,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

OP = "01JBCIRCANCEL"
CANCELED = "E_CANCELED_BY_USER"
_HAYABUSA_RUN = "atoami.runners.evtx.hayabusa.run_hayabusa_on_evtx_dir"


def _bind(case_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind an operation whose request is checked on every call; the binding is undone when the test ends."""
    case_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(operation_control, "_POLL_INTERVAL_SECONDS", 0.0)
    # Set first, so that the binding is removed again at the end of the test.
    monkeypatch.setenv(operation_control._ENV_CASE_DIR, "")
    monkeypatch.setenv(operation_control._ENV_OPERATION_ID, "")
    bind_current_operation(case_dir=case_dir, operation_id=OP)


@pytest.fixture
def cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], bool]]:
    """Bind an operation and return the function that asks for it to be canceled."""
    case_dir = tmp_path / "case"
    _bind(case_dir, monkeypatch)
    yield lambda: request_cancel(case_dir=case_dir, operation_id=OP, actor_username="alice")
    operation_control._poll_cache.reset()


def _context(tmp_path: Path, artifact_type: ArtifactType = ArtifactType.PREFETCH_DIR, capability: str = "prefetch_execution") -> RunContext:
    return RunContext(host_id="host-1", artifact_id="a-001", artifact_type=artifact_type, capability=capability, output_dir=tmp_path / "out")


def _prefetch_dir(tmp_path: Path, files: dict[str, bytes]) -> Path:
    directory = tmp_path / "Prefetch"
    directory.mkdir(exist_ok=True)
    for name, data in files.items():
        (directory / name).write_bytes(data)
    return directory


def _count(db_path: Path, table: str) -> int:
    with closing(sqlite3.connect(db_path)) as conn:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608 -- a literal table name of this test


def _scca_store(tmp_path: Path) -> Path:
    return tmp_path / "out" / "prefetch_execution" / "normalized.sqlite"


def _is_cancellation(error: BaseException) -> bool:
    return str(error).startswith(f"{CANCELED}:") and classify_runner_failure(str(error))[0].startswith("E_CANCELED_")


def test_a_request_before_the_runner_starts_stops_it_before_any_file_is_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-001, CIR-008: the previous rows stay, and a run without a request is unchanged."""
    directory = _prefetch_dir(tmp_path, {"A.pf": build(_sample(executable="A.EXE")), "B.pf": build(_sample(executable="B.EXE"))})
    runner = SccaPrefetchRunner()
    runner.run(context=_context(tmp_path), tool_path=None, artifact_path=directory)
    assert _count(_scca_store(tmp_path), "pf_files") == 2
    parsed: list[int] = []
    monkeypatch.setattr(scca, "parse_prefetch", lambda data: parsed.append(1) or parse_prefetch(data))

    cancel()
    with pytest.raises(OperationCanceledError) as raised:
        runner.run(context=_context(tmp_path), tool_path=None, artifact_path=directory)

    assert _is_cancellation(raised.value)
    assert not parsed
    assert _count(_scca_store(tmp_path), "pf_files") == 2


def test_a_request_while_files_are_scanned_stops_before_the_next_file_and_commits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-002: the reproduction of F-0067, a request made just before the first file is parsed."""
    directory = _prefetch_dir(tmp_path, {"A.pf": build(_sample(executable="A.EXE")), "B.pf": build(_sample(executable="B.EXE"))})
    parsed: list[int] = []

    def parse_and_cancel(data: bytes) -> Any:  # noqa: ANN401 -- the parser's own result
        parsed.append(1)
        cancel()
        return parse_prefetch(data)

    monkeypatch.setattr(scca, "parse_prefetch", parse_and_cancel)

    with pytest.raises(OperationCanceledError) as raised:
        SccaPrefetchRunner().run(context=_context(tmp_path), tool_path=None, artifact_path=directory)

    assert _is_cancellation(raised.value)
    assert parsed == [1], "the second file is not parsed"
    assert not _scca_store(tmp_path).exists()


def test_a_request_during_a_failure_that_is_only_a_warning_is_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-007: a file that cannot be read is a warning and the run goes on, but the request still stops it."""
    directory = _prefetch_dir(tmp_path, {"A.pf": b"not a prefetch file", "B.pf": build(_sample(executable="B.EXE"))})
    real = scca.parse_prefetch
    parsed: list[int] = []

    def parse_and_cancel(data: bytes) -> Any:  # noqa: ANN401 -- the parser's own result
        parsed.append(1)
        cancel()
        return real(data)

    monkeypatch.setattr(scca, "parse_prefetch", parse_and_cancel)

    with pytest.raises(OperationCanceledError) as raised:
        SccaPrefetchRunner().run(context=_context(tmp_path), tool_path=None, artifact_path=directory)

    assert _is_cancellation(raised.value)
    assert parsed == [1]


def _hayabusa_events(count: int) -> str:
    return "".join(HAYABUSA_ONE_RECORD.replace('"EventID":1', f'"EventID":{number}') for number in range(1, count + 1))


def _run_hayabusa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: int) -> RunContext:
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir(exist_ok=True)

    def fake_tool(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = hayabusa_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, _hayabusa_events(events), encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_RUN, fake_tool)
    context = _context(tmp_path, ArtifactType.EVTX_DIR, "event_timeline")
    HayabusaRunner().run_from_evtx_dir(context=context, hayabusa_path=tmp_path / "hayabusa", evtx_dir=evtx_dir)
    return context


def test_a_request_in_the_row_loop_of_the_flat_merge_rolls_back_and_keeps_the_previous_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-003: a runner that drives an external tool is stopped by the same row-loop check."""
    _run_hayabusa(tmp_path, monkeypatch, events=1)
    store = tmp_path / "out" / "event_timeline" / "normalized.sqlite"
    assert _count(store, "records") == 1
    real = HayabusaRunner._timeline_record
    built: list[int] = []

    def build_and_cancel(self: HayabusaRunner, event: dict[str, Any], context: RunContext) -> dict[str, Any]:
        built.append(1)
        if len(built) == 2:  # noqa: PLR2004 -- the second of three rows
            cancel()
        return real(self, event, context)

    monkeypatch.setattr(HayabusaRunner, "_timeline_record", build_and_cancel)

    with pytest.raises(OperationCanceledError) as raised:
        _run_hayabusa(tmp_path, monkeypatch, events=3)

    assert _is_cancellation(raised.value)
    assert len(built) == 2, "the third row is not built"
    with closing(sqlite3.connect(store)) as conn:
        assert [row[0] for row in conn.execute("SELECT event_id FROM records")] == [1], "the earlier run's row is intact"


def _scca_record(runner: SccaPrefetchRunner, context: RunContext, name: str) -> dict[str, Any]:
    return runner._record(parsed=parse_prefetch(build(_sample(executable=name))), source_file=f"{name}.pf", context=context)  # type: ignore[no-any-return]


def test_a_request_in_the_row_loop_of_the_parent_child_merge_leaves_no_half_row(tmp_path: Path, cancel: Callable[[], bool]) -> None:
    """CIR-004."""
    context = _context(tmp_path)
    runner = SccaPrefetchRunner()
    store = _scca_store(tmp_path)
    store.parent.mkdir(parents=True)
    runner._merge_records(normalized_db_path=store, incoming=[_scca_record(runner, context, "OLD.EXE")], context=context)
    parents, events = _count(store, "pf_files"), _count(store, "records")

    def rows() -> Iterator[dict[str, Any]]:
        yield _scca_record(runner, context, "A.EXE")
        cancel()
        yield _scca_record(runner, context, "B.EXE")
        yield _scca_record(runner, context, "C.EXE")

    with pytest.raises(OperationCanceledError):
        runner._merge_records(normalized_db_path=store, incoming=rows(), context=context)

    assert (_count(store, "pf_files"), _count(store, "records")) == (parents, events)
    with closing(sqlite3.connect(store)) as conn:
        assert [row[0] for row in conn.execute("SELECT executable_name FROM pf_files")] == ["OLD.EXE"]


def test_a_request_after_the_last_row_stops_each_merge_before_its_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-005: both store patterns."""
    context = _context(tmp_path)
    runner = SccaPrefetchRunner()
    store = _scca_store(tmp_path)
    store.parent.mkdir(parents=True)
    runner._merge_records(normalized_db_path=store, incoming=[_scca_record(runner, context, "OLD.EXE")], context=context)

    def rows_then_cancel() -> Iterator[dict[str, Any]]:
        yield _scca_record(runner, context, "A.EXE")
        cancel()

    with pytest.raises(OperationCanceledError):
        runner._merge_records(normalized_db_path=store, incoming=rows_then_cancel(), context=context)
    assert _count(store, "pf_files") == 1

    # The request above is permanent for the operation, so the flat store is made under a fresh one.
    operation_control._poll_cache.reset()
    new_case_dir = tmp_path / "case-2"
    _bind(new_case_dir, monkeypatch)
    _run_hayabusa(tmp_path, monkeypatch, events=1)
    flat = tmp_path / "out" / "event_timeline" / "normalized.sqlite"
    real = HayabusaRunner.build_event_timeline_records

    def build_then_cancel(self: HayabusaRunner, events: Any, context: RunContext) -> Iterator[dict[str, Any]]:  # noqa: ANN401 -- the runner's own argument
        yield from real(self, events, context)
        request_cancel(case_dir=new_case_dir, operation_id=OP, actor_username="alice")

    monkeypatch.setattr(HayabusaRunner, "build_event_timeline_records", build_then_cancel)
    with pytest.raises(OperationCanceledError):
        _run_hayabusa(tmp_path, monkeypatch, events=3)
    assert _count(flat, "records") == 1


def test_a_request_during_the_final_count_of_the_flat_merge_is_not_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-005: the count after the last row can take long; a request made in it stops the commit and the generation stays."""
    _run_hayabusa(tmp_path, monkeypatch, events=1)
    store = tmp_path / "out" / "event_timeline" / "normalized.sqlite"
    with closing(sqlite3.connect(store)) as conn:
        generation = conn.execute("PRAGMA user_version").fetchone()[0]
    real = HayabusaRunner._count_rows_for_sources

    def count_then_cancel(cursor: sqlite3.Cursor, sources: list[str]) -> int:
        counted = real(cursor, sources)
        cancel()
        return counted

    monkeypatch.setattr(HayabusaRunner, "_count_rows_for_sources", staticmethod(count_then_cancel))

    with pytest.raises(OperationCanceledError):
        _run_hayabusa(tmp_path, monkeypatch, events=2)

    with closing(sqlite3.connect(store)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == generation
        assert [row[0] for row in conn.execute("SELECT event_id FROM records")] == [1]


@pytest.mark.parametrize(
    ("runner_class", "artifact_type", "capability", "filename"),
    [
        (RecycleBinRunner, ArtifactType.RECYCLE_BIN_DIR, "recycle_bin_entries", "$I1234"),
        (RecentFileCacheRunner, ArtifactType.RECENTFILECACHE_DIR, "recentfilecache_entries", "RecentFileCache.bcf"),
    ],
)
def test_runners_that_read_files_one_by_one_stop_before_the_next_file(
    tmp_path: Path, cancel: Callable[[], bool], runner_class: type, artifact_type: ArtifactType, capability: str, filename: str
) -> None:
    """CIR-006: a file that would be read, and reported on, is not read."""
    directory = tmp_path / "input"
    directory.mkdir()
    (directory / filename).write_bytes(b"x" * 64)

    # Asked after the entry check of ``run``, so that it is the boundary in the file loop that is seen.
    real_run = runner_class._run

    def cancel_then_run(self: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the runner's own arguments
        cancel()
        return real_run(self, **kwargs)

    runner_class._run = cancel_then_run  # type: ignore[method-assign]
    try:
        with pytest.raises(OperationCanceledError):
            runner_class().run(context=_context(tmp_path, artifact_type, capability), tool_path=None, artifact_path=directory)
    finally:
        runner_class._run = real_run  # type: ignore[method-assign]

    assert not (tmp_path / "out" / capability / "normalized.sqlite").exists()


def test_the_long_passes_before_the_first_row_stop_at_their_own_boundary(tmp_path: Path, cancel: Callable[[], bool]) -> None:
    """CIR-006: the $MFT pass, the $J pass, the hive loop, the namespace walk, the $LogFile index and the ESE replay."""
    mft = tmp_path / "$MFT"
    mft.write_bytes(bytes(2048))
    journal = tmp_path / "$J"
    journal.write_bytes(bytes(4096))
    cancel()

    with pytest.raises(OperationCanceledError):
        mft_reader.read_directories(mft, 1024)
    with pytest.raises(OperationCanceledError):
        list(usn_record.iter_journal_records_and_ranges(journal))
    with pytest.raises(OperationCanceledError):
        ShellBagRunner._scan([tmp_path / "SYSTEM"], tmp_path, context=_context(tmp_path), with_logs=False)
    with pytest.raises(OperationCanceledError):
        list(_cim_reader._walk(SimpleNamespace(root=SimpleNamespace(name="ROOT")), classes=()))  # type: ignore[arg-type]
    log = LogFile.__new__(LogFile)
    log.layout = SimpleNamespace(page_size=4096, page_data_offset=64, offset_mask=0xFF, first_log_page=2, page_count=4)  # type: ignore[assignment]
    with pytest.raises(OperationCanceledError):
        log._index_records()
    with pytest.raises(OperationCanceledError):
        ese_engine.Replay.__new__(ese_engine.Replay).run([(SimpleNamespace(attached={}), [])])  # type: ignore[arg-type]


def test_a_replay_stopped_by_a_request_leaves_no_copy_to_be_taken_for_a_finished_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-006: the copy a replay was applying the logs to is removed, and the request is raised again."""
    from atoami.runners import ese_replay  # noqa: PLC0415

    original = tmp_path / "SRUDB.dat"
    original.write_bytes(bytes(8192))
    monkeypatch.setattr(ese_replay, "_trusted_header", lambda _data: (SimpleNamespace(page_size=4096), ""))  # the file is a dummy: no header to check
    monkeypatch.setattr(ese_replay, "_selected_logs", lambda _path, _header: ([(SimpleNamespace(), b"")], None, None))
    monkeypatch.setattr(ese_replay.database, "PageFile", lambda _path, _size: SimpleNamespace(close=lambda: None))

    def replay_run(self: object, logs: Any) -> None:  # noqa: ANN401 -- the engine's own argument
        _ = (self, logs)
        cancel()
        raise_if_canceled("replaying the ESE transaction logs")

    monkeypatch.setattr(ese_replay.Replay, "run", replay_run)

    with pytest.raises(OperationCanceledError):
        replay(original, tmp_path / "shared", "SRUDB.dat")

    assert not (tmp_path / "shared" / "SRUDB.dat").exists()


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_task_stopped_in_the_merge_is_canceled_and_not_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-009: through the scheduler, the marker says ``canceled`` and the previous rows stay."""
    case_id = "IR-CIR-009"
    case_dir = tmp_path / "cases" / case_id
    case_dir.mkdir(parents=True)
    _, manifest = _build_manifest(tmp_path=tmp_path, case_id=case_id, host_os="windows")

    def complete(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        _ = hayabusa_path
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_verbose(output_path, evtx_dir, HAYABUSA_ONE_RECORD, encoding="utf-8")

    monkeypatch.setattr(_HAYABUSA_RUN, complete)
    run_case_schedule(case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False)
    assert _hayabusa_runner_meta(case_dir)["status"] == "completed"
    store = case_dir / "host-1" / "evtx-001" / "event_timeline" / "normalized.sqlite"

    def cancel_after_the_tool(*, hayabusa_path: Path, evtx_dir: Path, output_path: Path) -> None:
        complete(hayabusa_path=hayabusa_path, evtx_dir=evtx_dir, output_path=output_path)
        cancel()

    monkeypatch.setattr(_HAYABUSA_RUN, cancel_after_the_tool)
    run_case_schedule(
        case_id=case_id, case_dir=case_dir, case_manifest=manifest, tool_paths=HAYABUSA_TOOL_PATHS, export_normalized_json=False, force=True
    )

    assert _hayabusa_runner_meta(case_dir)["status"] == "canceled"
    assert _count(store, "records") == 1


def test_without_a_request_the_check_point_does_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CIR-008: nothing bound, or bound and not asked."""
    raise_if_canceled("anything")
    _bind(tmp_path / "case", monkeypatch)
    raise_if_canceled("anything")
    operation_control._poll_cache.reset()


def test_a_request_at_the_first_log_stops_the_webcache_before_the_next_log_and_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-006, F-0079: the logs of a dirty WebCache are read one by one, a request stops before the next, and it is the task's, not a warning."""
    from atoami.runners.browser.browser import BrowserChildTableRunner  # noqa: PLC0415
    from atoami.runners.ese_replay import logfile  # noqa: PLC0415
    from tests.test_browser_webcache import ENTRIES, _artifact  # noqa: PLC0415

    artifact = _artifact(tmp_path, dirty=True, logs=True)
    folder = artifact / "alice/AppData/Local/Microsoft/Windows/WebCache"
    (folder / "V01copy.log").write_bytes((folder / "V01.log").read_bytes())  # a second candidate, read after V01.log
    context = _context(tmp_path, ArtifactType.BROWSER_DIR, ENTRIES)
    runner = BrowserChildTableRunner()
    store = tmp_path / "out" / ENTRIES / "normalized.sqlite"
    runner.run(context=context, tool_path=None, artifact_path=artifact)
    kept = _count(store, "records")
    assert kept > 0
    shutil.rmtree(tmp_path / "out" / "_ese")  # so that the logs are read again

    read: list[int] = []
    real = logfile.read_header

    def cancel_at_the_first(data: bytes) -> Any:  # noqa: ANN401 -- the reader's own result
        read.append(1)
        cancel()
        return real(data)

    monkeypatch.setattr(logfile, "read_header", cancel_at_the_first)

    with pytest.raises(OperationCanceledError) as raised:
        runner.run(context=_context(tmp_path, ArtifactType.BROWSER_DIR, ENTRIES), tool_path=None, artifact_path=artifact)

    assert _is_cancellation(raised.value)
    assert read == [1], "the second log is not read"
    assert not list((tmp_path / "out" / "_ese").rglob("*.dat")), "no copy is made"
    assert not list((tmp_path / "out" / "_ese").rglob("replay.json"))
    assert _count(store, "records") == kept, "the rows of the earlier run stay"


def test_a_request_after_the_logs_are_chosen_stops_the_replay_before_the_copy_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-006, F-0079: the copy of a database that may be large is not made once the operation is canceled."""
    from atoami.runners import ese_replay  # noqa: PLC0415

    original = tmp_path / "SRUDB.dat"
    original.write_bytes(bytes(8192))
    monkeypatch.setattr(ese_replay, "_trusted_header", lambda _data: (SimpleNamespace(page_size=4096), ""))  # the file is a dummy: no header to check

    def choose_then_cancel(_path: Path, _header: object) -> Any:  # noqa: ANN401 -- the selection's own result
        cancel()
        return [(SimpleNamespace(), b"")], None, None

    monkeypatch.setattr(ese_replay, "_selected_logs", choose_then_cancel)
    copied: list[int] = []
    monkeypatch.setattr(ese_replay.shutil, "copyfile", lambda *_args: copied.append(1))

    with pytest.raises(OperationCanceledError):
        replay(original, tmp_path / "shared", "SRUDB.dat")

    assert not copied
    assert not (tmp_path / "shared" / "SRUDB.dat").exists()


def test_a_request_between_the_completeness_checks_of_the_generations_stops_before_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-006, F-0079: each generation's check reads the whole log, so a request is seen between two of them."""
    from atoami.runners import ese_replay  # noqa: PLC0415
    from atoami.runners.ese_replay import database, logfile  # noqa: PLC0415
    from tests.test_ese_replay import _unpack  # noqa: PLC0415

    directory = _unpack("update", tmp_path / "evidence")  # generations 7 to 10, each followed by the next
    header = database.read_header((directory / "Db.edb").read_bytes()[:4096])
    assert header is not None
    checked: list[int] = []
    real = logfile.is_complete

    def check_and_cancel(data: bytes, log_header: Any) -> bool:  # noqa: ANN401 -- the check's own header argument
        checked.append(log_header.generation)
        cancel()
        return real(data, log_header)

    monkeypatch.setattr(logfile, "is_complete", check_and_cancel)

    with pytest.raises(OperationCanceledError):
        ese_replay._selected_logs(directory / "Db.edb", header)  # noqa: SLF001

    assert checked == [7], "generations 8 and 9 are not checked"


def test_a_decision_reached_while_canceled_is_not_kept_in_the_shared_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: Callable[[], bool]
) -> None:
    """CIR-006, F-0079: a request at the only log's header read leaves no ``replay.json`` of the fallback it would have reached."""
    from atoami.runners.browser.browser import BrowserChildTableRunner  # noqa: PLC0415
    from atoami.runners.ese_replay import logfile  # noqa: PLC0415
    from tests.test_browser_webcache import ENTRIES, _artifact  # noqa: PLC0415

    artifact = _artifact(tmp_path, dirty=True, logs=True)  # one candidate log
    runner = BrowserChildTableRunner()

    def cancel_and_fail_to_read(_data: bytes) -> None:
        cancel()

    monkeypatch.setattr(logfile, "read_header", cancel_and_fail_to_read)

    with pytest.raises(OperationCanceledError) as raised:
        runner.run(context=_context(tmp_path, ArtifactType.BROWSER_DIR, ENTRIES), tool_path=None, artifact_path=artifact)

    assert _is_cancellation(raised.value)
    assert not list((tmp_path / "out" / "_ese").rglob("replay.json"))
    assert not list((tmp_path / "out" / "_ese").rglob("*.dat"))
