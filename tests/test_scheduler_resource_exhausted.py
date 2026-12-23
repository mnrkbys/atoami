# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101
"""How the Worker classifies a runner that ran the host out of memory (ADR-0186, docs/design/14-quality-and-ops.md 14.2)."""

from __future__ import annotations

import errno
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from atoami.core import scheduler
from tests.test_scheduler import EVTX_DUMP_TOOL_PATHS, _build_evtx_dump_mapping
from tests.test_scheduler_disk_full import EVTX_DUMP_RUNNER, HAYABUSA_RUN, _request, _set_free_space, _work

if TYPE_CHECKING:
    from pathlib import Path


def _wrapped() -> RuntimeError:
    wrapper = RuntimeError("E_NORMALIZED_WRITE_FAILED: could not write the store")
    wrapper.__cause__ = OSError(errno.ENOMEM, "Cannot allocate memory")
    return wrapper


@pytest.mark.parametrize(
    "exc",
    [OSError(errno.ENOMEM, "Cannot allocate memory"), MemoryError(), _wrapped()],
    ids=["ENOMEM", "MemoryError", "wrapped-in-a-stage-code"],
)
def test_a_runner_that_ran_out_of_memory_fails_as_resource_exhausted_and_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    _set_free_space(monkeypatch, 1 << 40)

    def _failing(**_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr(HAYABUSA_RUN, _failing)

    result = _work(_request(tmp_path))

    assert (result.status, result.error_code, result.retryable) == ("failed", "E_RESOURCE_EXHAUSTED", True)


def test_another_failure_keeps_the_class_its_message_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_free_space(monkeypatch, 1 << 40)

    def _failing(**_kwargs: object) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(HAYABUSA_RUN, _failing)

    assert _work(_request(tmp_path)).error_code != "E_RESOURCE_EXHAUSTED"


SERVER_PATH = "/srv/secret-case/evidence/image.raw"


def _with_path() -> RuntimeError:
    wrapper = RuntimeError(f"E_NORMALIZED_WRITE_FAILED: could not write {SERVER_PATH}")
    wrapper.__cause__ = OSError(errno.ENOMEM, "Cannot allocate memory", SERVER_PATH)
    return wrapper


@pytest.mark.parametrize(
    "exc",
    [OSError(errno.ENOMEM, "Cannot allocate memory", SERVER_PATH), _with_path()],
    ids=["OSError-with-a-file-name", "wrapper-holding-a-path"],
)
def test_the_error_the_scheduler_stores_shows_no_path_for_want_of_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    """``WorkerRunResult.error`` is stored in the task result and returned by ``get_case_status``: only the OS's reason is in it."""
    _set_free_space(monkeypatch, 1 << 40)

    def _failing(**_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr(HAYABUSA_RUN, _failing)

    result = _work(_request(tmp_path))

    assert result.error_code == "E_RESOURCE_EXHAUSTED"
    assert "secret-case" not in (result.error or "")
    assert "Cannot allocate memory" in (result.error or "")


@pytest.mark.parametrize("exc", [OSError(errno.ENOMEM, "Cannot allocate memory", SERVER_PATH), MemoryError()], ids=["OSError", "MemoryError"])
def test_a_failed_removal_of_the_previous_raw_output_for_want_of_memory_is_resource_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    _set_free_space(monkeypatch, 1 << 40)
    request = replace(_request(tmp_path, runner_name=EVTX_DUMP_RUNNER, mapping=_build_evtx_dump_mapping()), resolved_tool_paths=EVTX_DUMP_TOOL_PATHS)

    def _unremovable(**_kwargs: object) -> None:
        raise exc

    monkeypatch.setattr(scheduler, "_cleanup_runner_outputs_before_execution", _unremovable)

    result = _work(request)

    assert (result.status, result.error_code, result.retryable) == ("failed", "E_RESOURCE_EXHAUSTED", True)
    assert "secret-case" not in (result.error or "")


def test_a_runner_s_own_read_before_run_is_inside_the_classification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``current_rules_digest`` reads the tool's rules before ``run()``; a host out of memory there fails the task, not the Worker."""
    from atoami.runners.evtx.hayabusa import HayabusaRunner  # noqa: PLC0415

    _set_free_space(monkeypatch, 1 << 40)

    def _digest(**_kwargs: object) -> str:
        raise OSError(errno.ENOMEM, "Cannot allocate memory", SERVER_PATH)

    monkeypatch.setattr(HayabusaRunner, "current_rules_digest", staticmethod(_digest))

    result = _work(_request(tmp_path))

    assert (result.status, result.error_code, result.retryable) == ("failed", "E_RESOURCE_EXHAUSTED", True)
    assert "secret-case" not in (result.error or "")
