# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The case lock while Windows refuses or does not find ``run.lock`` for a moment (docs/design/07-job-scheduler.md「ケース実行ロック」).

The refusals are a stand-in that fails a given number of times, the platform is named as Windows, and the waits are recorded instead of slept.
"""

# ruff: noqa: S101

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami import atomic_io
from atoami.core import run_lock

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(atomic_io.time, "sleep", slept.append)
    monkeypatch.setattr(atomic_io.sys, "platform", "win32")
    return slept


def _fail_on_the_lock(monkeypatch: pytest.MonkeyPatch, method: str, times: int, error: type[OSError] = PermissionError) -> None:
    """Make ``Path.<method>`` of a ``run.lock`` raise ``error`` for its next ``times`` calls."""
    real: Callable[..., object] = getattr(Path, method)
    left = [times]

    def stand_in(self: Path, *args: object, **kwargs: object) -> object:
        if self.name == "run.lock" and left[0]:
            left[0] -= 1
            raise error
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, stand_in)


def _hold(case_dir: Path, operation_id: str = "op-1") -> object:
    return run_lock.case_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id=operation_id, actor_username="tester")


@pytest.mark.parametrize("method", ["read_text", "unlink"])
def test_the_lock_is_released_after_a_few_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], method: str) -> None:
    with _hold(tmp_path):
        _fail_on_the_lock(monkeypatch, method, 3)

    assert not run_lock.run_lock_path(tmp_path).exists()
    assert len(waits) == 3


@pytest.mark.usefixtures("waits")
def test_a_reservation_is_adopted_after_a_few_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_lock.reserve_run_lock(case_dir=tmp_path, case_id="IR-1", operation="run", operation_id="op-1", actor_username="tester")
    _fail_on_the_lock(monkeypatch, "read_text", 3)

    assert run_lock.adopt_reserved_run_lock(case_dir=tmp_path, operation_id="op-1") is True
    holder = run_lock.read_lock_holder(tmp_path)
    assert holder is not None
    assert holder["state"] == "running"


@pytest.mark.usefixtures("waits")
def test_a_lock_that_stays_unreadable_is_left_and_said_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=run_lock.__name__), _hold(tmp_path):
        _fail_on_the_lock(monkeypatch, "read_text", 1_000)

    assert run_lock.run_lock_path(tmp_path).exists()
    assert "could not be read" in caplog.text
    assert "atoami unlock --case-id IR-1" in caplog.text


@pytest.mark.usefixtures("waits")
def test_a_lock_that_cannot_be_removed_is_said_so_and_the_refusal_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=run_lock.__name__), pytest.raises(PermissionError), _hold(tmp_path):
        _fail_on_the_lock(monkeypatch, "unlink", 1_000)

    assert run_lock.run_lock_path(tmp_path).exists()
    assert "could not be removed" in caplog.text


@pytest.mark.usefixtures("waits")
def test_another_operations_lock_is_not_removed_after_refusals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _hold(tmp_path, "other"):
        _fail_on_the_lock(monkeypatch, "read_text", 3)
        run_lock._release_own_run_lock(case_dir=tmp_path, case_id="IR-1", operation_id="mine")  # noqa: SLF001

        assert run_lock.run_lock_path(tmp_path).exists()


@pytest.mark.usefixtures("waits")
def test_a_lock_being_replaced_is_not_read_as_no_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _hold(tmp_path):
        _fail_on_the_lock(monkeypatch, "read_text", 1, FileNotFoundError)

        holder = run_lock.read_lock_holder(tmp_path)

        assert holder is not None
        assert holder["operation_id"] == "op-1"


@pytest.mark.parametrize(("platform", "slept"), [("win32", [0.02]), ("linux", [])])
def test_no_lock_is_answered_after_one_short_wait_on_windows_and_at_once_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], platform: str, slept: list[float]
) -> None:
    monkeypatch.setattr(atomic_io.sys, "platform", platform)

    assert run_lock.read_lock_holder(tmp_path) is None
    assert waits == slept


def _replace_the_lock_during_the_first_wait(case_dir: Path, monkeypatch: pytest.MonkeyPatch, take: Callable[[], None]) -> None:
    """Refuse the next removal, and let another process drop the lock and ``take`` a new one while the remover waits."""
    _fail_on_the_lock(monkeypatch, "unlink", 1)

    def another_process(_seconds: float) -> None:
        monkeypatch.setattr(atomic_io.time, "sleep", lambda _later: None)
        run_lock.run_lock_path(case_dir).unlink()
        take()

    monkeypatch.setattr(atomic_io.time, "sleep", another_process)


def _reserve(case_dir: Path, operation_id: str) -> None:
    run_lock.reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id=operation_id, actor_username="tester")


def _held_by(case_dir: Path) -> str:
    holder = run_lock.read_lock_holder(case_dir)
    assert holder is not None
    return str(holder["operation_id"])


@pytest.mark.usefixtures("waits")
def test_a_release_that_waits_leaves_the_lock_taken_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with _hold(tmp_path):
        _replace_the_lock_during_the_first_wait(tmp_path, monkeypatch, lambda: _reserve(tmp_path, "later"))

    assert _held_by(tmp_path) == "later"


@pytest.mark.usefixtures("waits")
def test_a_reservation_release_that_waits_leaves_the_lock_taken_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _reserve(tmp_path, "op-1")
    _replace_the_lock_during_the_first_wait(tmp_path, monkeypatch, lambda: _reserve(tmp_path, "later"))

    assert run_lock.release_reservation(case_dir=tmp_path, operation_id="op-1") is False
    assert _held_by(tmp_path) == "later"


@pytest.mark.usefixtures("waits")
def test_an_unlock_that_waits_stops_when_the_lock_it_saw_is_gone_for_another(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _reserve(tmp_path, "op-1")
    _replace_the_lock_during_the_first_wait(tmp_path, monkeypatch, lambda: _reserve(tmp_path, "later"))

    with pytest.raises(RuntimeError, match="E_STATE_CONFLICT_RUNNING"):
        run_lock.release_run_lock(tmp_path)

    assert _held_by(tmp_path) == "later"


@pytest.mark.parametrize(
    "damaged",
    ["{not json", "", '{"pid": 123}', '{"operation_id": 7}', '{"operation_id": ""}', '{"operation_id": "  "}'],
    ids=["garbled", "empty", "no-operation", "not-a-name", "empty-name", "blank-name"],
)
@pytest.mark.parametrize(("platform", "raised", "match"), [("win32", RuntimeError, "run 'atoami unlock' again"), ("linux", PermissionError, None)])
def test_an_unlock_of_a_damaged_lock_tries_once_and_leaves_what_is_there(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    waits: list[float],
    damaged: str,
    platform: str,
    raised: type[Exception],
    match: str | None,
) -> None:
    """A lock just created reads as a damaged one does, so a refused removal is not tried again: the new lock would go."""
    monkeypatch.setattr(atomic_io.sys, "platform", platform)
    lock = run_lock.run_lock_path(tmp_path)
    lock.write_text(damaged, encoding="utf-8")
    removals: list[Path] = []
    real_unlink = Path.unlink

    def unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self != lock:
            real_unlink(self, *args, **kwargs)  # type: ignore[arg-type]
            return
        removals.append(self)
        real_unlink(self)
        _reserve(tmp_path, "later")  # another process releases the damaged lock and takes its own meanwhile
        raise PermissionError

    monkeypatch.setattr(Path, "unlink", unlink)

    with pytest.raises(raised, match=match):
        run_lock.release_run_lock(tmp_path)

    assert (len(removals), _held_by(tmp_path)) == (1, "later")
    assert all(wait == 0.02 for wait in waits)  # only the look for a missing file, never a wait to remove


def test_looking_again_while_a_removal_waits_adds_no_waits_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float]) -> None:
    _reserve(tmp_path, "op-1")
    real_open = Path.open
    refusing: list[bool] = []

    def unlink(self: Path, *args: object, **kwargs: object) -> None:  # noqa: ARG001 -- signature must match Path.unlink
        refusing.append(True)
        raise PermissionError

    def open_(self: Path, *args: object, **kwargs: object) -> object:
        if self.name == "run.lock" and refusing:
            raise PermissionError
        return real_open(self, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(Path, "open", open_)

    with pytest.raises(PermissionError):
        run_lock.release_reservation(case_dir=tmp_path, operation_id="op-1")

    assert sum(waits) == pytest.approx(1.9)


@pytest.mark.usefixtures("waits")
def test_a_lock_that_is_gone_while_its_removal_waits_is_not_removed_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _reserve(tmp_path, "op-1")
    removals: list[Path] = []
    real_unlink = Path.unlink

    def unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == "run.lock":
            removals.append(self)
            real_unlink(self)  # another process got there first
            raise PermissionError
        real_unlink(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "unlink", unlink)

    assert run_lock.release_reservation(case_dir=tmp_path, operation_id="op-1") is True
    assert len(removals) == 1


@pytest.mark.usefixtures("waits")
def test_a_lock_is_gone_only_when_two_looks_in_a_row_do_not_find_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused look between two that find nothing is no second absence: the lock is still there to remove."""
    _reserve(tmp_path, "op-1")
    lock = run_lock.run_lock_path(tmp_path)
    looks: list[type[OSError] | None] = [FileNotFoundError, PermissionError, FileNotFoundError, None]
    real_read_bytes = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self == lock and looks and (error := looks.pop(0)) is not None:
            raise error
        return real_read_bytes(self)

    _fail_on_the_lock(monkeypatch, "unlink", 1)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    assert run_lock.release_reservation(case_dir=tmp_path, operation_id="op-1") is True
    assert not lock.exists()
