# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Fixtures every test gets."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import operation_control, scheduler
from tests.loader_support import FakeLoader
from tests.unreadable_support import deny  # noqa: F401 -- a fixture for the tests of unreadable evidence

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Where bind_current_operation publishes the running operation.
_BINDING_VARIABLES = (operation_control._ENV_CASE_DIR, operation_control._ENV_OPERATION_ID)


@pytest.fixture(autouse=True)
def loader(monkeypatch: pytest.MonkeyPatch) -> FakeLoader:
    """Every test starts on a host that has every OS library ``setup-tools`` checks for; a test takes some away through ``loader.missing`` (ADR-0210)."""
    fake = FakeLoader()
    monkeypatch.setattr("atoami.tool_setup.base.CDLL", fake)
    return fake


@pytest.fixture(autouse=True)
def _isolate_server_log(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep a test that starts the server (or an ad-hoc worker) from writing the real per-user log file, and from leaving its handlers on the root logger (ADR-0214)."""
    state = str(tmp_path_factory.mktemp("state"))
    monkeypatch.setenv("XDG_STATE_HOME", state)
    monkeypatch.setenv("LOCALAPPDATA", state)
    root = logging.getLogger()
    before = list(root.handlers)
    yield
    for handler in list(root.handlers):
        if handler not in before:
            handler.close()
            root.removeHandler(handler)


@pytest.fixture(autouse=True)
def _isolate_operation_binding(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Start every test unbound, and take away any binding the test made.

    bind_current_operation writes os.environ directly -- the external tools a runner
    starts have to see it -- and the in-process CLI commands tests run (`run`,
    `reanalyze`, `extract`) call it too. monkeypatch.delenv on a variable that is not
    set records nothing to undo, so a binding made during a test used to outlive it:
    test_tool_exec's cancellation tests left one pointing at a canceled operation, and
    the scheduler tests run after them saw their tools stopped.
    """
    for name in _BINDING_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    yield
    # Before monkeypatch's own undo, which puts back whatever was set before the test.
    for name in _BINDING_VARIABLES:
        os.environ.pop(name, None)


@pytest.fixture
def task_workers_run_in_this_process() -> Iterator[None]:
    """Run task workers in the test process instead of in the dedicated child processes.

    Every scheduler task normally runs in its own spawned child, also when
    ``max_workers`` is 1 (docs/design/07, CA-003 F-0068). A spawned child re-imports
    the real runner modules, so a runner stand-in installed with ``monkeypatch.setattr``
    in the test process never reaches it. Tests that fake a runner through such a patch
    apply this fixture explicitly to keep the worker in the test process; the child
    boundary itself is exercised without this fixture by the F-0068 tests in
    tests/test_scheduler.py (a one-worker run gives each task its own child, and a
    worker killed mid-task fails only its own task).

    The patch survives a mid-test ``monkeypatch.undo()``: it replaces
    ``_run_task_in_own_process`` through the module, so a worker patched after the
    undo is still reached, and it restores itself when the test ends.
    """
    real = scheduler._run_task_in_own_process
    scheduler._run_task_in_own_process = lambda request: scheduler._run_runnable_task_worker(request)  # noqa: PLW0108 -- late binding: a test may patch the worker after this fixture ran
    try:
        yield
    finally:
        scheduler._run_task_in_own_process = real


@pytest.fixture(autouse=True)
def _skip_where_no_symlink_may_be_made(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows without the privilege to create symbolic links (WinError 1314): skip a test that makes one itself.

    A link the product tries to make still fails as it would for a user, so the test sees what the product does then.
    """
    if os.name != "nt":
        return
    real = os.symlink

    def symlink(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- the signature of os.symlink
        try:
            real(*args, **kwargs)
        except OSError as exc:
            caller = sys._getframe(1)  # noqa: SLF001
            while caller.f_back is not None and Path(caller.f_code.co_filename).stem in ("_local", "_abc", "pathlib"):
                caller = caller.f_back
            if getattr(exc, "winerror", None) != 1314 or Path(caller.f_code.co_filename).parent.name != "tests":
                raise
            pytest.skip("needs the privilege to create symbolic links")

    monkeypatch.setattr(os, "symlink", symlink)
