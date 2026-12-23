# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

import errno
import sqlite3
from pathlib import Path
from typing import NamedTuple

import pytest

from atoami.core import failure
from atoami.core.failure import (
    DISK_FULL_FREE_BYTES,
    classify_runner_failure,
    free_space_below_threshold,
    is_disk_full,
)

# (message, expected error_code, expected retryable) per docs/design/14-quality-and-ops.md 14.2.
CLASSIFICATIONS = [
    # Category defaults.
    ("E_INPUT_NOT_FOUND: memory_dir not found: D:/evidence", "E_INPUT_NOT_FOUND", False),
    ("E_CONFIG_PLUGIN_NOT_SUPPORTED: unknown plugin", "E_CONFIG_PLUGIN_NOT_SUPPORTED", False),
    ("E_TOOL_EXEC_FAILED: vol exited with code 1", "E_TOOL_EXEC_FAILED", True),
    ("E_TOOL_TIMEOUT: volatility3 exceeded 3600 seconds", "E_TOOL_TIMEOUT", True),
    ("E_PARSE_DATETIME_TZ_UNKNOWN: timezone offset is required", "E_PARSE_DATETIME_TZ_UNKNOWN", True),
    # Documented exceptions to the category default.
    ("E_TOOL_NOT_FOUND: hayabusa executable not found: C:/x.exe", "E_TOOL_NOT_FOUND", False),
    (
        "E_STORE_SERIALIZATION_CONTRACT_VIOLATION: database locked during merge",
        "E_STORE_SERIALIZATION_CONTRACT_VIOLATION",
        False,
    ),
    # PARSE is retryable by default because a truncated tool output is replaced by a
    # re-run; a corrupt CIM repository is evidence, and is identical on every run.
    (
        "E_PARSE_CIM_INVALID_DATABASE: cannot open CIM repository at D:/wbem: Error: No mappings",
        "E_PARSE_CIM_INVALID_DATABASE",
        False,
    ),
    # A store failure carries the STORE default; the point of the code is that the message
    # no longer falls back to E_TOOL_EXEC_FAILED and blames the external tool.
    ("E_NORMALIZED_WRITE_FAILED: pecmd merge failed on C:/cases/normalized.sqlite: file is not a database", "E_NORMALIZED_WRITE_FAILED", True),
    # ARTIFACT is not a category, so these only classify through the explicit table.
    ("E_ARTIFACT_NOT_MATERIALIZED: extracted files were pruned", "E_ARTIFACT_NOT_MATERIALIZED", False),
]


@pytest.mark.parametrize(("message", "expected_code", "expected_retryable"), CLASSIFICATIONS)
def test_classify_runner_failure_follows_the_taxonomy(message: str, expected_code: str, expected_retryable: bool) -> None:
    assert classify_runner_failure(message) == (expected_code, expected_retryable)


def test_message_without_a_code_keeps_the_permissive_default() -> None:
    """A failure the runner does not model stays retryable so the task is re-submitted."""
    assert classify_runner_failure("'NoneType' object is not subscriptable") == ("E_TOOL_EXEC_FAILED", True)


def test_unknown_category_stays_retryable_but_keeps_its_code() -> None:
    """Dropping a task from the next run is worse than one wasted retry."""
    assert classify_runner_failure("E_FUTURE_SOMETHING_NEW: from a later chapter") == ("E_FUTURE_SOMETHING_NEW", True)


def test_code_is_only_read_from_the_start_of_the_message() -> None:
    """A code quoted inside a sentence is not the failure's own classification."""
    assert classify_runner_failure("wrapped: E_INPUT_NOT_FOUND: nested") == ("E_TOOL_EXEC_FAILED", True)


def _sqlite_error(errorcode: int) -> sqlite3.Error:
    """A sqlite3.Error carrying ``errorcode`` without driving sqlite into a real failure."""
    return type("SqliteFailure", (sqlite3.Error,), {"sqlite_errorcode": errorcode})("cannot write the database")


def _wrapped(exc: BaseException, *, via_cause: bool) -> RuntimeError:
    """A runner-style wrapper that hides the space failure behind its own exception."""
    wrapper = RuntimeError("E_NORMALIZED_WRITE_FAILED: pecmd merge failed")
    if via_cause:
        wrapper.__cause__ = exc
    else:
        wrapper.__context__ = exc
    return wrapper


# DSK-001 (docs/design/14-quality-and-ops.md 14.3): the full-disk cases first, the not-full-disk ones after.
DISK_FULL_VERDICTS = [
    pytest.param(OSError(errno.ENOSPC, "No space left on device"), True, id="enospc"),
    pytest.param(_sqlite_error(sqlite3.SQLITE_FULL), True, id="sqlite_full"),
    pytest.param(_wrapped(OSError(errno.ENOSPC, "No space left on device"), via_cause=True), True, id="enospc_as_cause"),
    pytest.param(_wrapped(_sqlite_error(sqlite3.SQLITE_FULL), via_cause=False), True, id="sqlite_full_as_context"),
    pytest.param(OSError(errno.EACCES, "Permission denied"), False, id="other_errno"),
    pytest.param(_sqlite_error(sqlite3.SQLITE_IOERR), False, id="sqlite_ioerr"),
    pytest.param(_sqlite_error(sqlite3.SQLITE_CANTOPEN), False, id="sqlite_cantopen"),
]

# The helper looks EDQUOT up with a getattr default because Windows has no such errno;
# this module must collect there too, so the EDQUOT case is only added where the errno exists.
if hasattr(errno, "EDQUOT"):
    DISK_FULL_VERDICTS.insert(1, pytest.param(OSError(errno.EDQUOT, "Disk quota exceeded"), True, id="edquot"))


@pytest.mark.parametrize(("exc", "expected"), DISK_FULL_VERDICTS)
def test_is_disk_full_follows_dsk_001(exc: BaseException, expected: bool) -> None:
    assert is_disk_full(exc) is expected


def test_is_disk_full_terminates_on_a_chain_that_loops_back() -> None:
    """__cause__ and __context__ may point at each other; the walk must not spin forever."""
    first = RuntimeError("first")
    second = RuntimeError("second")
    first.__context__ = second
    second.__cause__ = first
    assert is_disk_full(first) is False


class _DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


@pytest.mark.parametrize(
    ("free", "expected_below"),
    [
        (DISK_FULL_FREE_BYTES - 1, True),
        (DISK_FULL_FREE_BYTES, False),
        (DISK_FULL_FREE_BYTES + 1, False),
    ],
)
def test_free_space_is_compared_strictly_against_the_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free: int, expected_below: bool
) -> None:
    """Exactly 16 MiB is still "at least 16 MiB": the design says 未満 (strictly below)."""
    monkeypatch.setattr(failure.shutil, "disk_usage", lambda _path: _DiskUsage(total=10 * 1024**3, used=0, free=free))
    assert free_space_below_threshold(tmp_path) == (expected_below, free)


def test_free_space_measures_the_nearest_existing_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A path the failure prevented from existing is still measured on its filesystem."""
    measured: list[Path] = []

    def fake_disk_usage(path: Path) -> object:
        measured.append(path)
        return _DiskUsage(total=10 * 1024**3, used=0, free=DISK_FULL_FREE_BYTES)

    monkeypatch.setattr(failure.shutil, "disk_usage", fake_disk_usage)
    missing = tmp_path / "capability" / "normalized.sqlite"
    assert free_space_below_threshold(missing) == (False, DISK_FULL_FREE_BYTES)
    assert measured == [tmp_path]


def test_unmeasurable_free_space_is_not_decided_as_a_full_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe that cannot say anything must not stop the run by itself."""

    def raise_oserror(_path: Path) -> object:
        raise OSError(errno.EIO, "cannot stat the filesystem")

    monkeypatch.setattr(failure.shutil, "disk_usage", raise_oserror)
    assert free_space_below_threshold(tmp_path) == (False, -1)
