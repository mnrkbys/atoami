# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""How long a replacement and a read of a replaced file are retried (atoami/atomic_io.py).

The operation is a stand-in that fails a given number of times, and the waits are recorded instead of slept.
"""

# ruff: noqa: S101

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami import atomic_io

if TYPE_CHECKING:
    from collections.abc import Callable


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(atomic_io.time, "sleep", slept.append)
    return slept


def _fail_first(monkeypatch: pytest.MonkeyPatch, method: str, times: int, error: type[OSError]) -> list[Path]:
    """Make ``Path.<method>`` raise ``error`` for its first ``times`` calls; returns the paths it was called on."""
    real: Callable[..., object] = getattr(Path, method)
    calls: list[Path] = []

    def stand_in(self: Path, *args: object, **kwargs: object) -> object:
        calls.append(self)
        if len(calls) <= times:
            raise error
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, stand_in)
    return calls


@pytest.mark.parametrize(("platform", "failures"), [("win32", 12), ("linux", 4)])
def test_a_replacement_succeeds_on_the_last_attempt_the_platform_allows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], platform: str, failures: int
) -> None:
    monkeypatch.setattr(atomic_io.sys, "platform", platform)
    target = tmp_path / "state.json"
    calls = _fail_first(monkeypatch, "replace", failures, PermissionError)

    atomic_io.atomic_write_json(target, {"new": 1})

    assert (len(calls), len(waits)) == (failures + 1, failures)
    assert json.loads(target.read_text(encoding="utf-8")) == {"new": 1}


@pytest.mark.parametrize(("platform", "attempts", "seconds"), [("win32", 13, 1.9), ("linux", 5, 0.2)])
def test_a_replacement_that_never_succeeds_keeps_the_old_file_and_no_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], platform: str, attempts: int, seconds: float
) -> None:
    monkeypatch.setattr(atomic_io.sys, "platform", platform)
    target = tmp_path / "state.json"
    target.write_text("old", encoding="utf-8")
    calls = _fail_first(monkeypatch, "replace", 1_000, PermissionError)

    with pytest.raises(PermissionError):
        atomic_io.atomic_write_json(target, {"new": 1})

    assert (len(calls), sum(waits)) == (attempts, pytest.approx(seconds))
    assert target.read_text(encoding="utf-8") == "old"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    ("platform", "error", "failures"), [("win32", PermissionError, 12), ("win32", FileNotFoundError, 4), ("linux", PermissionError, 4)]
)
def test_a_read_is_retried_until_the_replaced_file_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], platform: str, error: type[OSError], failures: int
) -> None:
    monkeypatch.setattr(atomic_io.sys, "platform", platform)
    target = tmp_path / "case.yaml"
    target.write_text("whole", encoding="utf-8")
    _fail_first(monkeypatch, "read_text", failures, error)

    assert atomic_io.read_text_with_retry(target) == "whole"
    assert len(waits) == failures


@pytest.mark.parametrize(("platform", "attempts"), [("win32", 5), ("linux", 1)])
def test_a_missing_file_is_reported_after_a_moment_on_windows_and_at_once_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waits: list[float], platform: str, attempts: int
) -> None:
    monkeypatch.setattr(atomic_io.sys, "platform", platform)
    calls = _fail_first(monkeypatch, "read_text", 0, FileNotFoundError)

    with pytest.raises(FileNotFoundError):
        atomic_io.read_text_with_retry(tmp_path / "absent")

    assert (len(calls), len(waits)) == (attempts, attempts - 1)
