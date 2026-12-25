# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""External tool execution: output draining, cancellation and process-tree stopping.

These drive real subprocesses (the running interpreter) because what they verify is
the interaction with the OS: a pipe that fills up, and a tool that outlives a
terminate aimed only at its direct child.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from atoami.core.operation_control import bind_current_operation, request_cancel
from atoami.runners import tool_exec
from atoami.runners.tool_exec import run_tool, run_tool_streaming, run_tool_to_file, run_tool_with_input
from tests.subprocess_support import patch_subprocess

#: Comfortably past the OS pipe buffer (64 KiB on Windows), which is where a
#: launcher that polls without draining would deadlock.
_LARGE_OUTPUT_BYTES = 4 * 1024 * 1024

OPERATION_ID = "op-1"


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_a_tool_that_outgrows_the_pipe_buffer_still_completes() -> None:
    """The wait loop must drain stdout while it waits, not just watch for the exit."""
    completed = run_tool(
        _python(f"import sys; sys.stdout.write('x' * {_LARGE_OUTPUT_BYTES})"),
        tool_name="bulk-writer",
        timeout_seconds=60,
    )

    assert len(completed.stdout) == _LARGE_OUTPUT_BYTES


def test_a_tool_streaming_to_a_file_can_also_fill_its_stderr(tmp_path: Path) -> None:
    """stdout goes to a file here, but stderr is still a pipe that has to keep draining."""
    stdout_path = tmp_path / "out.txt"

    stderr_text = run_tool_to_file(
        _python(f"import sys; sys.stdout.write('o' * 1024); sys.stderr.write('e' * {_LARGE_OUTPUT_BYTES})"),
        tool_name="bulk-writer",
        stdout_path=stdout_path,
        timeout_seconds=60,
    )

    assert stdout_path.stat().st_size == 1024
    assert len(stderr_text) == _LARGE_OUTPUT_BYTES


def test_a_cancellation_request_stops_a_running_tool(tmp_path: Path) -> None:
    """A foreground run binds the operation too, so this path is not background-only."""
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    request_cancel(case_dir=tmp_path, operation_id=OPERATION_ID, actor_username="tester")

    started_at = time.monotonic()
    with pytest.raises(RuntimeError, match="E_CANCELED_DURING_TOOL_RUN"):
        run_tool(_python("import time; time.sleep(120)"), tool_name="sleeper", timeout_seconds=120)

    assert time.monotonic() - started_at < 30


def test_cancellation_stops_the_children_the_tool_started(tmp_path: Path) -> None:
    """docs/design/07: a surviving grandchild would keep its grip on the artifact."""
    heartbeat = tmp_path / "heartbeat.txt"
    grandchild = f"""
import time
while True:
    with open({str(heartbeat)!r}, 'a') as handle:
        handle.write('.')
    time.sleep(0.05)
"""
    tool = f"""
import subprocess, sys, time
subprocess.Popen([sys.executable, '-c', {grandchild!r}])
time.sleep(120)
"""
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    request_cancel(case_dir=tmp_path, operation_id=OPERATION_ID, actor_username="tester")

    with pytest.raises(RuntimeError, match="E_CANCELED_DURING_TOOL_RUN"):
        run_tool(_python(tool), tool_name="spawner", timeout_seconds=120)

    # The grandchild outlives a terminate aimed at its parent alone, so a still-growing
    # heartbeat is exactly the failure this asserts against.
    settled = heartbeat.stat().st_size if heartbeat.exists() else 0
    time.sleep(1.0)
    assert (heartbeat.stat().st_size if heartbeat.exists() else 0) == settled


def _endless_input() -> Iterator[bytes]:
    """Input far larger than a pipe buffer, so that a tool that stops reading blocks the write."""
    while True:
        yield b"x" * (8 * 1024 * 1024)


def test_a_cancellation_reaches_a_write_blocked_on_a_tool_that_stopped_reading(tmp_path: Path) -> None:
    """The write blocks once the pipe is full; the supervision must still see the cancellation and stop the tool."""
    bind_current_operation(case_dir=tmp_path, operation_id=OPERATION_ID)
    canceler = threading.Timer(1.0, request_cancel, kwargs={"case_dir": tmp_path, "operation_id": OPERATION_ID, "actor_username": "tester"})
    canceler.start()

    started_at = time.monotonic()
    with pytest.raises(RuntimeError, match="E_CANCELED_DURING_TOOL_RUN"):
        run_tool_with_input(_python("import time; time.sleep(120)"), _endless_input(), tool_name="sleeper", timeout_seconds=120)

    canceler.join()
    assert time.monotonic() - started_at < 30


def test_a_timeout_reaches_a_write_blocked_on_a_tool_that_stopped_reading() -> None:
    started_at = time.monotonic()
    with pytest.raises(RuntimeError, match="E_TOOL_TIMEOUT"):
        run_tool_with_input(_python("import time; time.sleep(120)"), _endless_input(), tool_name="sleeper", timeout_seconds=1)

    assert time.monotonic() - started_at < 30


@pytest.mark.parametrize("error", [RuntimeError, OSError, ValueError])
def test_a_failing_input_stops_the_tool_instead_of_ending_its_input(tmp_path: Path, error: type[Exception]) -> None:
    """Closing standard input after a failed read would let the tool finish on a part of the input and look successful."""
    marker = tmp_path / "finished"
    tool = f"import sys, pathlib; data = sys.stdin.buffer.read(); pathlib.Path({str(marker)!r}).write_bytes(data)"

    def failing_input() -> Iterator[bytes]:
        yield b"first part"
        message = "the read failed"
        raise error(message)

    with pytest.raises(error, match="the read failed"):
        run_tool_with_input(_python(tool), failing_input(), tool_name="reader", timeout_seconds=60)

    assert not marker.exists()


@pytest.mark.parametrize("error", [RuntimeError, OSError, ValueError])
def test_an_input_that_fails_when_it_is_opened_stops_the_tool_and_is_raised(tmp_path: Path, error: type[Exception]) -> None:
    """An iterable may open its source in ``__iter__``; that failure is the input's too, not a silent end of the feeder."""
    marker = tmp_path / "finished"
    tool = f"import sys, pathlib; sys.stdin.buffer.read(); pathlib.Path({str(marker)!r}).write_text('done')"

    class _Unopenable:
        def __iter__(self) -> Iterator[bytes]:
            message = "the open failed"
            raise error(message)

    with pytest.raises(error, match="the open failed"):
        run_tool_with_input(_python(tool), _Unopenable(), tool_name="reader", timeout_seconds=60)

    assert not marker.exists()


def test_a_tool_receives_its_input_and_its_failure_is_reported() -> None:
    run_tool_with_input(_python("import sys; sys.exit(0 if sys.stdin.buffer.read() == b'ab' else 1)"), [b"a", b"b"], tool_name="reader")
    with pytest.raises(RuntimeError, match="E_TOOL_EXEC_FAILED.*boom"):
        run_tool_with_input(_python("import sys; sys.stderr.write('boom'); sys.exit(2)"), [b"a"], tool_name="reader")


def test_a_tool_that_overruns_its_timeout_is_stopped(tmp_path: Path) -> None:
    """The timeout survives the move off subprocess.run's own timeout handling."""
    _ = tmp_path
    started_at = time.monotonic()

    with pytest.raises(RuntimeError, match="E_TOOL_TIMEOUT"):
        run_tool(_python("import time; time.sleep(120)"), tool_name="sleeper", timeout_seconds=1)

    assert time.monotonic() - started_at < 30


# ---------------------------------------------------------------------------
# A descendant the tree termination cannot reach (F-0027)
# ---------------------------------------------------------------------------

#: Long enough for the stop, both drains and process startup, short enough that a
#: regression is reported as a failure instead of stalling the suite.
_BOUNDED_STOP_SECONDS = 90.0


def _holder_source(pid_path: Path, stop_path: Path) -> str:
    """A process that records its PID and then simply refuses to finish on its own."""
    return f"""
import os, time
with open({str(pid_path)!r}, 'w') as handle:
    handle.write(str(os.getpid()))
deadline = time.monotonic() + 120
while time.monotonic() < deadline and not os.path.exists({str(stop_path)!r}):
    time.sleep(0.05)
"""


def _orphan_pipe_holder_tool(pid_path: Path, stop_path: Path) -> list[str]:
    """A tool that leaves a descendant holding its stdout/stderr behind, then exits.

    Because the tool is already gone when the stop is issued, ``taskkill /T`` has no
    parent link left to walk from its PID. The descendant inherited the pipes, so they
    never reach EOF either: nothing but an owned process boundary reaches it, and
    nothing but a bound on the drain gets the stop to return at all.
    """
    tool = f"""
import subprocess, sys
subprocess.Popen([sys.executable, '-c', {_holder_source(pid_path, stop_path)!r}])
"""
    return _python(tool)


def _hidden_descendant_tool(pid_path: Path, stop_path: Path) -> list[str]:
    """A tool that stays alive alongside a descendant which kept none of its output.

    With the descendant's stdio on the null device, the tool's pipes reach EOF the
    moment the tool itself is force-killed. EOF therefore proves only that no pipe
    writer is left -- not that the tree is empty -- and treating it as the stop's
    completion condition reports a survivor as a clean stop.
    """
    tool = f"""
import subprocess, sys, time
subprocess.Popen(
    [sys.executable, '-c', {_holder_source(pid_path, stop_path)!r}],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
time.sleep(120)
"""
    return _python(tool)


def _run_tool_bounded(command: list[str], **kwargs: object) -> BaseException | None:
    """Run ``run_tool`` on a daemon thread and return what it raised, or fail on a hang.

    The defect this guards against is an unbounded wait, and a test that simply calls
    ``run_tool`` would reproduce it by stalling the whole suite rather than failing.
    """
    outcome: list[BaseException | None] = []

    def _call() -> None:
        try:
            run_tool(command, **kwargs)
        except BaseException as exc:  # noqa: BLE001 -- the raised failure is the assertion subject
            outcome.append(exc)
        else:
            outcome.append(None)

    worker = threading.Thread(target=_call, daemon=True)
    worker.start()
    worker.join(_BOUNDED_STOP_SECONDS)
    if worker.is_alive():
        pytest.fail(f"run_tool did not return within {_BOUNDED_STOP_SECONDS:.0f}s; the process-tree stop is unbounded")
    return outcome[0]


def _stop_holder(pid_path: Path, stop_path: Path) -> None:
    """Release the descendant the test deliberately left running."""
    stop_path.write_text("stop", encoding="utf-8")
    if not pid_path.exists():
        return
    with contextlib.suppress(OSError, ValueError):
        os.kill(int(pid_path.read_text(encoding="utf-8").strip()), signal.SIGTERM)


def _await_holder_pid(pid_path: Path) -> int:
    """The descendant's PID, once it has had a chance to record it."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with contextlib.suppress(OSError, ValueError):
            return int(pid_path.read_text(encoding="utf-8").strip())
        time.sleep(0.05)
    pytest.fail(f"the descendant never recorded its PID at {pid_path}")


def _process_is_alive(pid: int) -> bool:
    """Whether the PID still names a running process, without signalling it.

    On Windows ``os.kill`` terminates rather than probes, so the exit code is read
    through the API instead -- the same check CR-018 used to catch the survivor.
    """
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    import ctypes
    from ctypes import wintypes

    process_query_limited_information = 0x1000
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, wintypes.LPDWORD)
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

    handle = kernel32.OpenProcess(process_query_limited_information, wintypes.BOOL(0), pid)
    if not handle:
        return False
    exit_code = wintypes.DWORD()
    try:
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _assert_gone(pid: int) -> None:
    """Termination is asynchronous, so give the PID a bounded moment to disappear."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not _process_is_alive(pid):
            return
        time.sleep(0.05)
    pytest.fail(f"pid {pid} outlived the process-tree stop")


def test_a_descendant_that_outlived_the_tool_is_stopped_with_it(tmp_path: Path) -> None:
    """docs/design/07「キャンセル完了条件」: the completion condition is the tree, not the child.

    The tool exits the moment it has spawned, so by the time the stop runs there is no
    parent link left for a tree walk to follow. Only a boundary the descendant was
    placed inside -- the job object on Windows, the process group on POSIX -- still
    names it, and only that can end the wait: the pipes it inherited never reach EOF.
    """
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    try:
        raised = _run_tool_bounded(
            _orphan_pipe_holder_tool(pid_path, stop_path),
            tool_name="orphan-spawner",
            timeout_seconds=3,
        )
        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        _assert_gone(_await_holder_pid(pid_path))
        assert "still running" not in str(raised)
    finally:
        _stop_holder(pid_path, stop_path)


def _drain_stream(lines: Iterator[str]) -> bool:
    """Take every line the tool sends and never stop it early."""
    for _ in lines:
        pass
    return False


def _run_stream_bounded(command: list[str], **kwargs: object) -> BaseException | None:
    """Same bounded guard as :func:`_run_tool_bounded`, for a streamed run."""
    outcome: list[BaseException | None] = []

    def _call() -> None:
        try:
            run_tool_streaming(command, consume=_drain_stream, **kwargs)
        except BaseException as exc:  # noqa: BLE001 -- the raised failure is the assertion subject
            outcome.append(exc)
        else:
            outcome.append(None)

    worker = threading.Thread(target=_call, daemon=True)
    worker.start()
    worker.join(_BOUNDED_STOP_SECONDS)
    if worker.is_alive():
        pytest.fail(f"run_tool_streaming did not return within {_BOUNDED_STOP_SECONDS:.0f}s; the streamed deadline is unbounded")
    return outcome[0]


def test_a_streamed_run_times_out_when_a_dead_child_leaves_the_pipes_open(tmp_path: Path) -> None:
    """The streamed deadline watches the stream, not the direct child.

    The child exited the moment it spawned, so a check that stopped at ``poll()`` would
    wait out whatever the inheriting descendant does: the pipes never reach EOF on their
    own, and without the deadline the run hangs until the holder gives up.
    """
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    try:
        raised = _run_stream_bounded(
            _orphan_pipe_holder_tool(pid_path, stop_path),
            tool_name="orphan-spawner",
            timeout_seconds=3,
        )
        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        _assert_gone(_await_holder_pid(pid_path))
    finally:
        _stop_holder(pid_path, stop_path)


def test_a_streamed_run_times_out_when_a_descendant_holds_only_the_stderr(tmp_path: Path) -> None:
    """stdout's EOF is the consumer's, not the run's: a stderr-only survivor cannot outlive the deadline.

    The tool prints its one line and exits with the stdout pipe released, so the consumer
    sees EOF and is done -- while a descendant keeps the inherited stderr open. The run
    must still face its deadline and take the survivor with it.
    """
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    tool = f"""
import subprocess, sys
subprocess.Popen(
    [sys.executable, '-c', {_holder_source(pid_path, stop_path)!r}],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
)
print("last line")
"""
    try:
        raised = _run_stream_bounded(_python(tool), tool_name="stderr-holder", timeout_seconds=3)

        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        _assert_gone(_await_holder_pid(pid_path))
    finally:
        _stop_holder(pid_path, stop_path)


def test_a_tool_that_closes_its_pipes_and_keeps_working_still_faces_the_deadline(tmp_path: Path) -> None:
    """EOF on both pipes is not the end of the tool: the deadline waits for the process itself.

    The direct child redirects its stdout and stderr to the null device and goes on
    working, so both pumps drain immediately and ``poll()`` never turns nonzero -- only a
    finish that watches the process under the run's deadline ends this run on time.
    """
    pid_path = tmp_path / "tool.pid"
    tool = f"""
import os, time
with open({str(pid_path)!r}, 'w') as handle:
    handle.write(str(os.getpid()))
devnull = os.open(os.devnull, os.O_WRONLY)
os.dup2(devnull, 1)
os.dup2(devnull, 2)
time.sleep(120)
"""
    raised = _run_stream_bounded(_python(tool), tool_name="stdio-dropper", timeout_seconds=3)

    assert isinstance(raised, RuntimeError)
    assert str(raised).startswith("E_TOOL_TIMEOUT:")
    _assert_gone(_await_holder_pid(pid_path))


@pytest.mark.skipif(sys.platform != "win32", reason="the job object is the Windows process-tree boundary")
def test_a_descendant_that_kept_no_output_is_stopped_even_when_taskkill_is_refused(tmp_path: Path, monkeypatch) -> None:
    """The survivor CR-018 reproduced: EOF arrived, and the descendant was still running.

    Its stdio is on the null device, so force-killing the tool drains the pipes and a
    stop that reads completion off them declares success. The job object is asked
    instead, and it both ends the descendant and counts what is left.
    """
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    patch_subprocess(monkeypatch, tool_exec, "run", _refused_taskkill)
    try:
        raised = _run_tool_bounded(
            _hidden_descendant_tool(pid_path, stop_path),
            tool_name="hidden-spawner",
            timeout_seconds=3,
        )
        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        _assert_gone(_await_holder_pid(pid_path))
        # The refusal is not worth reporting: the boundary established the tree is empty.
        assert "still running" not in str(raised)
    finally:
        _stop_holder(pid_path, stop_path)


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill is the Windows fallback when no job object is available")
def test_a_refused_stop_without_a_boundary_is_reported_rather_than_ignored(tmp_path: Path, monkeypatch) -> None:
    """Where nothing can confirm the tree is empty, the stop must not claim that it is.

    An environment that cannot give the tool a job object leaves the pipes as the only
    evidence there is, and EOF alone does not establish the completion condition. A
    refused termination is therefore carried into the failure the operator reads.
    """
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"

    # The job object is refused, not the whole boundary step: the tool still has to be
    # resumed, which is what an environment without job objects would also do.
    monkeypatch.setattr(tool_exec, "_claim_process_tree", lambda _process, _memory_limit_bytes=None: None)
    patch_subprocess(monkeypatch, tool_exec, "run", _refused_taskkill)
    try:
        raised = _run_tool_bounded(
            _orphan_pipe_holder_tool(pid_path, stop_path),
            tool_name="orphan-spawner",
            timeout_seconds=3,
        )
        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        assert "could not be confirmed stopped" in str(raised)
        assert "taskkill exited with code 1" in str(raised)
        assert "Access is denied" in str(raised)
    finally:
        _stop_holder(pid_path, stop_path)


def _refused_taskkill(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess:
    """A ``taskkill`` the OS declined, the way it does for a more privileged tool."""
    return subprocess.CompletedProcess(args=["taskkill"], returncode=1, stdout="", stderr="ERROR: Access is denied.")


#: Far longer than an interpreter needs to reach its first statement, so a tool that has
#: written nothing after this really was held before it ran.
_STARTUP_GRACE_SECONDS = 3.0


@pytest.mark.skipif(sys.platform != "win32", reason="the pre-assignment window is a Windows job object concern")
def test_the_tool_cannot_run_before_its_job_object_holds_it(tmp_path: Path, monkeypatch) -> None:
    """docs/design/07「外部ツールの停止」: 割り当て前に実行させない。

    Assigning the job after the tool was already running left a window in which it
    could spawn a descendant outside the boundary -- unreachable by a refused taskkill
    and uncounted by the job, so the stop reported success with it still alive. The
    tool is created suspended, so the window has no instant in it to use.
    """
    marker = tmp_path / "tool-ran.txt"
    observed: dict[str, object] = {}
    real_claim = tool_exec._claim_process_tree

    def _watch_then_claim(process: object, memory_limit_bytes: int | None = None) -> object:
        # The barrier sits *before* the assignment, which is where the window was. A
        # tool free to run would have reached its first statement many times over by
        # the time the job is created.
        time.sleep(_STARTUP_GRACE_SECONDS)
        observed["ran_before_assignment"] = marker.exists()
        return real_claim(process, memory_limit_bytes)

    monkeypatch.setattr(tool_exec, "_claim_process_tree", _watch_then_claim)

    run_tool(_python(f"open({str(marker)!r}, 'w').close()"), tool_name="marker-writer", timeout_seconds=60)

    assert observed["ran_before_assignment"] is False
    assert marker.exists(), "the tool was never resumed"


@pytest.mark.skipif(sys.platform != "win32", reason="the pre-assignment window is a Windows job object concern")
def test_a_descendant_spawned_at_the_tool_s_first_instruction_is_still_stopped(tmp_path: Path, monkeypatch) -> None:
    """The escape CR-019 reproduced, with the fallback refused so only the job can act.

    The tool's very first statement spawns a descendant that keeps none of the output,
    and taskkill is denied. Nothing but an owned boundary established before the tool
    ran can reach that descendant, and nothing but the job can report whether it did.
    """
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    real_claim = tool_exec._claim_process_tree

    def _pause_then_claim(process: object, memory_limit_bytes: int | None = None) -> object:
        # The barrier goes where the escape used to fit: ahead of the assignment, long
        # enough that a running tool would certainly have spawned before the job exists.
        time.sleep(_STARTUP_GRACE_SECONDS)
        return real_claim(process, memory_limit_bytes)

    monkeypatch.setattr(tool_exec, "_claim_process_tree", _pause_then_claim)
    patch_subprocess(monkeypatch, tool_exec, "run", _refused_taskkill)
    try:
        raised = _run_tool_bounded(
            _hidden_descendant_tool(pid_path, stop_path),
            tool_name="hidden-spawner",
            timeout_seconds=3,
        )
        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        _assert_gone(_await_holder_pid(pid_path))
        assert "still running" not in str(raised)
    finally:
        _stop_holder(pid_path, stop_path)


# ---------------------------------------------------------------------------
# .dll tools run through tools.dotnet (docs/design/08「外部ツールの起動」)
# ---------------------------------------------------------------------------


def _fake_dotnet(tmp_path: Path) -> Path:
    """A stand-in runtime that echoes the argv it was given, one argument per line."""
    script = tmp_path / "dotnet"
    script.write_text(f"#!{sys.executable}\nimport sys\nprint('\\n'.join(sys.argv[1:]))\n", encoding="utf-8")
    script.chmod(0o755)
    return script


@pytest.mark.skipif(os.name == "nt", reason="the stand-in runtime is a script launched through its shebang")
def test_a_dll_tool_is_launched_as_its_argument_to_dotnet(tmp_path: Path) -> None:
    dotnet = _fake_dotnet(tmp_path)
    tool = tmp_path / "net" / "LECmd.DLL"

    with tool_exec.dotnet_host(dotnet):
        completed = run_tool([str(tool), "-d", "in"], tool_name="lecmd")
        run_tool_to_file([str(tool), "--sync"], tool_name="recmd", stdout_path=tmp_path / "out.txt")

    assert completed.stdout.splitlines() == [str(tool), "-d", "in"]
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").splitlines() == [str(tool), "--sync"]


_PRINT_LOCALE = "import os; print(os.environ.get('LC_ALL'), os.environ.get('LANG'), os.environ.get('ATOAMI_INHERITED'))"


@pytest.mark.skipif(os.name == "nt", reason="the stand-in runtime is a script launched through its shebang")
def test_a_dll_tool_runs_in_the_invariant_culture_with_the_rest_of_the_environment_inherited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """08「.NETツールのカルチャ」: the shell's locale must not decide how EZ Tools write dates."""
    monkeypatch.setenv("LC_ALL", "th_TH.UTF-8")
    monkeypatch.setenv("LANG", "th_TH.UTF-8")
    monkeypatch.setenv("ATOAMI_INHERITED", "kept")
    dotnet = tmp_path / "dotnet"
    dotnet.write_text(f"#!{sys.executable}\n{_PRINT_LOCALE}\n", encoding="utf-8")
    dotnet.chmod(0o755)
    tool = tmp_path / "JLECmd.dll"

    with tool_exec.dotnet_host(dotnet):
        completed = run_tool([str(tool)], tool_name="jlecmd")
        run_tool_to_file([str(tool)], tool_name="jlecmd", stdout_path=tmp_path / "out.txt")

    assert completed.stdout.strip() == "C.UTF-8 th_TH.UTF-8 kept"
    assert (tmp_path / "out.txt").read_text(encoding="utf-8").strip() == "C.UTF-8 th_TH.UTF-8 kept"
    assert os.environ["LC_ALL"] == "th_TH.UTF-8"


def test_any_other_tool_inherits_the_locale_unchanged(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LC_ALL", "th_TH.UTF-8")
    monkeypatch.setenv("LANG", "th_TH.UTF-8")
    monkeypatch.setenv("ATOAMI_INHERITED", "kept")

    with tool_exec.dotnet_host(tmp_path / "dotnet"):
        completed = run_tool(_python(_PRINT_LOCALE), tool_name="native")

    assert completed.stdout.strip() == "th_TH.UTF-8 th_TH.UTF-8 kept"


def test_a_dll_tool_without_a_dotnet_runtime_fails_as_a_missing_setting(tmp_path: Path) -> None:
    """The backstop for a caller that reaches a runner without run's up-front check."""
    with pytest.raises(ValueError, match=r"^E_CONFIG_TOOL_DOTNET_REQUIRED"):
        run_tool([str(tmp_path / "RECmd.dll")], tool_name="recmd")


def test_a_dotnet_runtime_that_is_not_there_is_reported_as_a_missing_tool(tmp_path: Path) -> None:
    with tool_exec.dotnet_host(tmp_path / "no-such-dotnet"), pytest.raises(FileNotFoundError, match=r"^E_TOOL_NOT_FOUND"):
        run_tool([str(tmp_path / "RECmd.dll")], tool_name="recmd")


def test_an_executable_tool_is_launched_as_is_even_with_a_runtime_set(tmp_path: Path) -> None:
    """The rule reads the tool path alone: an .exe on Windows or a native binary never gets a prefix."""
    with tool_exec.dotnet_host(tmp_path / "dotnet"):
        completed = run_tool(_python("print('native')"), tool_name="native")

    assert completed.stdout.strip() == "native"


def test_the_runtime_applies_only_inside_the_block(tmp_path: Path) -> None:
    with tool_exec.dotnet_host(tmp_path / "dotnet"):
        pass

    with pytest.raises(ValueError, match=r"^E_CONFIG_TOOL_DOTNET_REQUIRED"):
        run_tool([str(tmp_path / "RECmd.dll")], tool_name="recmd")


def _worker_running_a_tool(tool: list[str], *, via: str) -> list[str]:
    """A stand-in for the task worker: a process that starts ``tool`` and waits for it."""
    code = f"""
import sys
from pathlib import Path
from atoami.runners.tool_exec import run_tool, run_tool_streaming, run_tool_to_file
tool = {tool!r}
if {via!r} == 'run_tool':
    run_tool(tool, tool_name='held-tool', timeout_seconds=120)
else:
    run_tool_to_file(tool, tool_name='held-tool', stdout_path=Path(sys.argv[1]), timeout_seconds=120)
"""
    return [sys.executable, "-c", code]


def _tool_with_a_descendant(pid_path: Path, descendant_pid_path: Path, stop_path: Path) -> list[str]:
    """A tool that records its own PID and, on Windows, a descendant that records another."""
    spawn = (
        f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {_holder_source(descendant_pid_path, stop_path)!r}])"
        if sys.platform == "win32"
        else ""
    )
    return _python(f"{spawn}\n{_holder_source(pid_path, stop_path)}")


@pytest.mark.parametrize("via", ["run_tool", "run_tool_to_file"])
def test_killing_the_worker_stops_the_tool_it_started(tmp_path: Path, via: str) -> None:
    """TLF-001, docs/design/07「外部ツールの停止」: the tool's lifetime ends with its worker's.

    The worker is a child process the test kills outright. Nothing in it gets to run a
    stop, so only a tie made at launch can end the tool; on Windows the job object ends
    the tool's descendants with it.
    """
    pid_path = tmp_path / "tool.pid"
    descendant_pid_path = tmp_path / "descendant.pid"
    stop_path = tmp_path / "tool.stop"
    worker = subprocess.Popen(  # noqa: S603 -- argv list, shell=False
        [*_worker_running_a_tool(_tool_with_a_descendant(pid_path, descendant_pid_path, stop_path), via=via), str(tmp_path / "out.txt")],
    )
    try:
        tool_pid = _await_holder_pid(pid_path)
        descendant_pid = _await_holder_pid(descendant_pid_path) if sys.platform == "win32" else None
        worker.kill()
        worker.wait()

        _assert_gone(tool_pid)
        if descendant_pid is not None:
            _assert_gone(descendant_pid)
    finally:
        worker.kill()
        _stop_holder(pid_path, stop_path)
        _stop_holder(descendant_pid_path, stop_path)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG is Linux-only")
def test_a_tool_whose_worker_ended_before_the_death_signal_was_set_does_not_run(tmp_path: Path) -> None:
    """TLF-002: a parent that is not the one that started the tool means the signal was missed."""
    marker = tmp_path / "tool-ran.txt"
    process = subprocess.Popen(  # noqa: S603 -- argv list, shell=False
        _python(f"open({str(marker)!r}, 'w').close()"),
        preexec_fn=tool_exec._die_with_parent(os.getpid() + 1),  # noqa: PLW1509 -- the child hook under test
    )

    assert process.wait(timeout=30) == 1
    assert not marker.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="a descendant left after a normal exit is a Windows job object concern")
def test_a_descendant_left_after_a_normal_exit_stops_when_the_worker_closes_the_job(tmp_path: Path) -> None:
    """TLF-003: the exit code and output are returned as they were; the job then takes the descendant."""
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    tool = _python(
        f"import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {_holder_source(pid_path, stop_path)!r}], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"deadline = time.monotonic() + 30\n"
        f"def recorded():\n"
        f"    try:\n"
        f"        return open({str(pid_path)!r}).read().strip().isdigit()\n"
        f"    except OSError:\n"
        f"        return False\n"
        f"while time.monotonic() < deadline and not recorded():\n"
        f"    time.sleep(0.05)\n"
        f"print('done')"
    )
    try:
        completed = run_tool(tool, tool_name="spawner", timeout_seconds=60)

        assert completed.returncode == 0
        assert completed.stdout.strip() == "done"
        # The tool exited only once the descendant had recorded its PID, so the job's close is what ended it.
        _assert_gone(_await_holder_pid(pid_path))
    finally:
        _stop_holder(pid_path, stop_path)


@pytest.mark.skipif(sys.platform != "win32", reason="KILL_ON_JOB_CLOSE is a Windows job object limit")
def test_a_job_that_refuses_kill_on_close_still_bounds_the_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TLF-004: losing the tie to the worker leaves the job as the stop boundary."""
    pid_path = tmp_path / "holder.pid"
    stop_path = tmp_path / "holder.stop"
    monkeypatch.setattr(tool_exec._kernel32, "SetInformationJobObject", lambda *_args: 0)
    patch_subprocess(monkeypatch, tool_exec, "run", _refused_taskkill)
    try:
        raised = _run_tool_bounded(_hidden_descendant_tool(pid_path, stop_path), tool_name="hidden-spawner", timeout_seconds=3)

        assert isinstance(raised, RuntimeError)
        assert str(raised).startswith("E_TOOL_TIMEOUT:")
        _assert_gone(_await_holder_pid(pid_path))
    finally:
        _stop_holder(pid_path, stop_path)


def test_a_streamed_stop_that_took_the_whole_tree_does_not_report_survivors() -> None:
    """The stop reaps the direct child before it asks whether the group is empty.

    A group whose leader has exited but is not yet collected still exists to a membership test, so a check made before the
    collection reports a tree that is gone as "still has members" (the message of a cancelled ad-hoc job said so with no
    process left).
    """
    command = [sys.executable, "-c", "import sys, time; print('started'); sys.stdout.flush(); time.sleep(60)"]

    raised = _run_stream_bounded(command, tool_name="sleeper", timeout_seconds=1)

    assert isinstance(raised, RuntimeError)
    assert str(raised).startswith("E_TOOL_TIMEOUT:")
    for report in ("still has members", "still running", "could not be confirmed"):
        assert report not in str(raised)


def test_a_tool_runs_in_the_given_working_directory_and_otherwise_in_the_parents(tmp_path: Path) -> None:
    """HBL-004: only a caller that passes ``cwd`` moves the tool; every other tool keeps the parent's directory."""
    command = [sys.executable, "-c", "import os; print(os.getcwd())"]
    workdir = tmp_path / "work"
    workdir.mkdir()

    moved = run_tool(command, tool_name="probe", cwd=workdir)
    kept = run_tool(command, tool_name="probe")

    assert Path(moved.stdout.strip()).samefile(workdir)
    assert Path(kept.stdout.strip()).samefile(Path.cwd())


@pytest.mark.parametrize(
    ("stderr", "hinted"),
    [
        ("No Python at '\"C:\\gone\\python.exe'", True),
        ("error: uv trampoline failed to spawn Python child process\n  Caused by: entity not found (os error 2)", True),
        ("error: uv trampoline failed to spawn Python child process\n  Caused by: path not found (os error 3)", True),
        ("error: uv trampoline failed to spawn Python child process\n  Caused by: permission denied (os error 5)", False),
    ],
    ids=["python.org", "uv-file-gone", "uv-path-gone", "uv-access-denied"],
)
def test_a_venv_python_whose_base_is_gone_names_the_command_that_makes_it_again(stderr: str, *, hinted: bool) -> None:
    command = [sys.executable, "-c", "import sys; sys.stderr.write(sys.argv[1]); sys.exit(103)", stderr]

    with pytest.raises(RuntimeError, match=r"^E_TOOL_EXEC_FAILED: x exited with code 103: ") as raised:
        run_tool(command, tool_name="x")

    assert ("setup-tools install --tool" in str(raised.value)) is hinted
