# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The driver refuses a MemProcFS whose times the host's time zone would shift (docs/design/08-runner-contract.md「起動」, ADR-0283)."""

from __future__ import annotations

import pytest

from atoami.runners.memory.memprocfs_driver import driver


def _as(monkeypatch: pytest.MonkeyPatch, platform: str, version: str) -> None:
    monkeypatch.setattr(driver.sys, "platform", platform)
    monkeypatch.setattr(driver, "version", lambda _name: version)


@pytest.mark.parametrize("arguments", [["--output-dir", "out", "--", "-device", "image"], ["scan"], ["owner"]])
def test_an_older_release_is_refused_outside_windows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    """MTZ-001."""
    _as(monkeypatch, "linux", "5.19.7")

    assert driver.main(arguments) == 1
    assert "5.19.8 or later is required" in capsys.readouterr().err


@pytest.mark.parametrize(
    "version", ["5.19.8rc1", "5.19.8.dev1", "5.19.8.0rc1", "5.19.7+local", "5.19", "5.19.8-SNAPSHOT", "5.19.8invalid", "unknown"]
)
def test_a_version_below_the_minimum_is_refused_however_it_is_written(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    """MTZ-001."""
    _as(monkeypatch, "linux", version)

    refusal = driver.refusal_of_shifted_times()

    assert refusal is not None
    assert "setup-tools install --tool memprocfs" in refusal


@pytest.mark.parametrize(
    ("platform", "version"),
    [
        ("linux", "5.19.8"),
        ("linux", "5.19.8+local"),
        ("linux", "5.19.8.post1"),
        ("linux", "5.19.8.0"),
        ("linux", "5.19.8.1rc1"),
        ("linux", "5.19.8.post1.dev1"),
        ("linux", "5.19.9rc1"),
        ("linux", "5.20"),
        ("win32", "5.19.4"),
    ],
)
def test_a_release_whose_times_are_right_is_not_refused(monkeypatch: pytest.MonkeyPatch, platform: str, version: str) -> None:
    """MTZ-002."""
    _as(monkeypatch, platform, version)

    assert driver.refusal_of_shifted_times() is None


def test_an_older_release_still_tells_its_version(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """MTZ-003: what a run records is asked before anything is analyzed."""
    _as(monkeypatch, "linux", "5.19.7")
    monkeypatch.setattr(driver, "yara_library_present", lambda: False)

    assert driver.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("5.19.7\n")
