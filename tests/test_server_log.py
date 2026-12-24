# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""DSK-017: the server's per-process log file, its place, rotation, pruning and best-effort behaviour (ADR-0214)."""

from __future__ import annotations

import logging
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.core import server_log
from atoami.core.server_log import configure_logging as _configure_logging
from atoami.core.server_log import log_directory, process_is_dead, prune

if TYPE_CHECKING:
    from collections.abc import Iterator


def configure_logging(*, directory: Path) -> Path | None:
    """``configure_logging`` as a fresh server process calls it: pytest puts its own handlers on the root logger for each phase, which would stop ``basicConfig`` adding stderr."""
    logging.getLogger().handlers = []
    return _configure_logging(directory=directory)


HOME = Path("/home/someone")


@pytest.fixture(autouse=True)
def _fresh_root_logger() -> Iterator[None]:
    """Start from a root logger with no handlers, as a server process does (basicConfig adds stderr only then), and put pytest's back."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    root.handlers = []
    yield
    for handler in root.handlers:
        handler.close()
    root.handlers = handlers
    root.setLevel(level)


@pytest.mark.skipif(os.name == "nt", reason="the POSIX rule asks the running OS what an absolute path is")
@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"XDG_STATE_HOME": "/state"}, Path("/state/atoami")),
        ({}, HOME / ".local" / "state" / "atoami"),
        ({"XDG_STATE_HOME": ""}, HOME / ".local" / "state" / "atoami"),
        ({"XDG_STATE_HOME": "relative/state"}, HOME / ".local" / "state" / "atoami"),
    ],
)
def test_the_posix_directory_follows_the_xdg_rule(environ: dict[str, str], expected: Path) -> None:
    assert log_directory(environ, HOME, windows=False) == expected


def test_the_windows_directory_is_under_local_app_data() -> None:
    assert log_directory({"LOCALAPPDATA": "C:/Users/x/AppData/Local"}, HOME, windows=True) == Path("C:/Users/x/AppData/Local/atoami")
    assert log_directory({}, HOME, windows=True) == HOME / "AppData" / "Local" / "atoami"


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 -- our own interpreter
    process.wait()
    return process.pid


def test_a_process_is_shown_dead_only_by_proof_of_absence() -> None:
    assert not process_is_dead(os.getpid())
    assert process_is_dead(_dead_pid())


def _touch(directory: Path, name: str, age: int) -> Path:
    path = directory / name
    path.write_text("x", encoding="utf-8")
    os.utime(path, (1_700_000_000 - age, 1_700_000_000 - age))
    return path


def test_pruning_keeps_the_newest_dead_files_and_never_a_live_or_unknown_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = 4_000_001
    unknown = 4_000_002
    monkeypatch.setattr(server_log, "process_is_dead", lambda pid: pid not in {live, unknown})
    kept_live = _touch(tmp_path, f"mcp-server-{live}.log", age=9_000)  # the oldest and idle: still not removable
    kept_unknown = _touch(tmp_path, f"mcp-server-{unknown}.log.1", age=9_001)
    dead = [_touch(tmp_path, f"mcp-server-{100 + n}.log", age=n) for n in range(5)]
    stranger = _touch(tmp_path, "notes.log", age=9_999)

    prune(tmp_path, keep=3)

    assert [path.exists() for path in dead] == [True, True, True, False, False]
    assert kept_live.exists()
    assert kept_unknown.exists()
    assert stranger.exists()


def test_pruning_never_removes_this_processs_own_file(tmp_path: Path) -> None:
    own = _touch(tmp_path, f"mcp-server-{os.getpid()}.log", age=1)

    prune(tmp_path, keep=0)

    assert own.exists()


def test_the_file_gets_the_record_with_a_timestamp_and_stderr_keeps_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = configure_logging(directory=tmp_path / "state")

    logging.getLogger("atoami.test").error("what happened: location=temp")

    assert path == tmp_path / "state" / f"mcp-server-{os.getpid()}.log"
    assert path is not None
    line = path.read_text(encoding="utf-8")
    assert "ERROR atoami.test: what happened: location=temp" in line
    assert line[:4].isdigit()  # the asctime
    assert "what happened: location=temp" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_the_directory_and_file_are_private(tmp_path: Path) -> None:
    path = configure_logging(directory=tmp_path / "state")
    logging.getLogger("t").error("x")

    assert path is not None
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_file_rotates_at_five_mebibytes_with_one_backup(tmp_path: Path) -> None:
    path = configure_logging(directory=tmp_path)
    assert path is not None
    big = "y" * 100_000
    for _ in range(130):
        logging.getLogger("t").error(big)

    names = sorted(entry.name for entry in tmp_path.iterdir())
    assert names == [f"mcp-server-{os.getpid()}.log", f"mcp-server-{os.getpid()}.log.1"]
    assert path.stat().st_size <= server_log.MAX_BYTES


def test_a_directory_that_cannot_be_created_warns_once_and_leaves_stderr_logging(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a directory", encoding="utf-8")

    assert configure_logging(directory=blocker / "state") is None
    logging.getLogger("t").error("still reaches stderr")

    err = capsys.readouterr().err
    assert err.count("could not be set up") == 1
    assert "still reaches stderr" in err


def test_a_write_that_fails_after_startup_warns_once_and_the_process_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = configure_logging(directory=tmp_path)
    assert path is not None

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    for handler in logging.getLogger().handlers:
        if isinstance(handler, server_log._PrivateRotatingFileHandler):  # noqa: SLF001
            monkeypatch.setattr(handler, "_open", full)
    for _ in range(3):
        logging.getLogger("t").error("lost to the file")

    err = capsys.readouterr().err
    assert err.count("could not be written") == 1
    assert err.count("lost to the file") == 3


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_an_older_log_of_a_reused_pid_is_made_private_before_it_is_appended_to(tmp_path: Path) -> None:
    older = tmp_path / f"mcp-server-{os.getpid()}.log"
    older.write_text("earlier\n", encoding="utf-8")
    older.chmod(0o644)

    configure_logging(directory=tmp_path)
    logging.getLogger("t").error("new diagnostics")

    assert stat.S_IMODE(older.stat().st_mode) == 0o600
    assert "earlier" in older.read_text(encoding="utf-8")
    assert "new diagnostics" in older.read_text(encoding="utf-8")


def test_a_file_named_for_an_impossible_pid_neither_aborts_startup_nor_is_removed(tmp_path: Path) -> None:
    huge = _touch(tmp_path, f"mcp-server-{'9' * 40}.log", age=5)

    path = configure_logging(directory=tmp_path)

    assert path is not None
    assert huge.exists()


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="counts descriptors through /proc")
def test_a_log_file_whose_permissions_cannot_be_set_leaks_no_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(directory=tmp_path)

    def denied(*_args: object) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "fchmod", denied)
    before = len(list(Path("/proc/self/fd").iterdir()))
    for _ in range(3):
        for handler in logging.getLogger().handlers:
            if isinstance(handler, server_log._PrivateRotatingFileHandler):  # noqa: SLF001
                handler.close()  # the next record opens the file again
        logging.getLogger("t").error("still reaches stderr")
    after = len(list(Path("/proc/self/fd").iterdir()))

    assert after <= before
    assert capsys.readouterr().err.count("still reaches stderr") == 3
