# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A host short of memory is not a property of the evidence: ``E_RESOURCE_EXHAUSTED``, not ``E_EVIDENCE_UNREADABLE`` (ADR-0186)."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from atoami.core import integrity
from atoami.core.failure import is_out_of_memory, is_retryable
from atoami.core.integrity import UnreadableInputError, read_checked
from atoami.mcp import evidence_target
from atoami.mcp.errors import ToolFailure
from atoami.runners.memory.adhoc_worker import E_INTERNAL, E_RESOURCE_EXHAUSTED, _classify_failure
from tests.mcp_evidence_harness import CASE_ID, HOST_ID, access_entries, evidence_case
from tests.mcp_harness import error

FILES = {"image.raw": b"I" * 100, "sub/other.bin": b"O" * 50}
ENOMEM = OSError(errno.ENOMEM, "Cannot allocate memory")


def _target(tmp_path: Path) -> evidence_target.EvidenceTarget:
    context, _, _ = evidence_case(tmp_path, FILES, artifact_type="memory_dir", artifact_id="memory_dir-001")
    return evidence_target.open_target(context, case_id=CASE_ID, host_id=HOST_ID, artifact_id="memory_dir-001")


@pytest.mark.parametrize("error", [OSError(errno.ENOMEM, "Cannot allocate memory"), MemoryError()], ids=["ENOMEM", "MemoryError"])
def test_a_host_out_of_memory_during_the_verification_is_a_resource_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    target = _target(tmp_path)

    def refuse(_path: Path, _check: object = None) -> str:
        raise error

    monkeypatch.setattr(integrity, "sha256_of_file", refuse)

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [target.root / "image.raw"])

    failure = caught.value.error_object
    assert failure.error_code == "E_RESOURCE_EXHAUSTED"
    assert failure.details["resource"] == "memory"
    assert failure.details["artifact_id"] == "memory_dir-001"
    assert failure.details["reason"]
    assert set(failure.details) == {"resource", "artifact_id", "reason"}
    assert "evidence is unchanged" in failure.message
    assert "sent again" in failure.message
    assert str(tmp_path) not in failure.message + str(failure.details)  # no server path


def test_another_read_failure_is_still_unreadable_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = _target(tmp_path)

    def refuse(path: Path, _check: object = None) -> str:
        raise OSError(errno.EIO, "Input/output error", str(path))

    monkeypatch.setattr(integrity, "sha256_of_file", refuse)

    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [target.root / "image.raw"])

    assert caught.value.error_object.error_code == "E_EVIDENCE_UNREADABLE"


def test_read_checked_leaves_out_of_memory_and_a_full_disk_alone_and_wraps_the_rest(tmp_path: Path) -> None:
    def raising(code: int, text: str) -> object:
        def read() -> None:
            raise OSError(code, text)

        return read

    for code, text in ((errno.ENOMEM, "Cannot allocate memory"), (errno.ENOSPC, "No space left on device")):
        with pytest.raises(OSError, match=text) as caught:
            read_checked(tmp_path, raising(code, text))  # type: ignore[arg-type]
        assert not isinstance(caught.value, UnreadableInputError)
    with pytest.raises(UnreadableInputError):
        read_checked(tmp_path, raising(errno.EIO, "Input/output error"))  # type: ignore[arg-type]


def test_the_chain_is_followed() -> None:
    wrapped = RuntimeError("wrapper")
    wrapped.__cause__ = ENOMEM

    assert is_out_of_memory(wrapped)
    assert is_out_of_memory(MemoryError())
    assert not is_out_of_memory(OSError(errno.EIO, "Input/output error"))
    assert not is_out_of_memory(OSError(errno.ENOSPC, "No space left on device"))


def test_the_pipeline_re_runs_a_task_that_ended_for_want_of_memory() -> None:
    assert is_retryable("E_RESOURCE_EXHAUSTED") is True


def test_a_worker_finish_says_the_same_code_for_a_failure_that_names_it_and_for_a_raw_one() -> None:
    from atoami.mcp.errors import memory_exhausted_failure  # noqa: PLC0415

    named = memory_exhausted_failure("memory_dir-001", "Cannot allocate memory")
    wrapped = _classify_failure(named, tool="windows.vadinfo.VadInfo")
    raw = _classify_failure(OSError(errno.ENOMEM, "Cannot allocate memory"), tool="windows.vadinfo.VadInfo")
    unrelated = _classify_failure(OSError(errno.EIO, "Input/output error"), tool="windows.vadinfo.VadInfo")

    assert wrapped[0] == raw[0] == E_RESOURCE_EXHAUSTED
    assert wrapped[1].count("E_RESOURCE_EXHAUSTED") == 1  # the evidence read's own message, not wrapped in another
    assert "sent again" in wrapped[1]
    assert "sent again" in raw[1]
    assert unrelated[0] == E_INTERNAL


def _read_args(artifact: str = "memory_dir-001", path: str = "image.raw") -> dict[str, str]:
    return {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": artifact, "path": path}


def test_a_read_that_ran_out_of_memory_is_audited_as_a_failed_read_with_its_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The access log records ``read_failed`` and keeps the artifact and the path that were resolved (06章「失敗した参照の記録」)."""
    context, case_dir, _ = evidence_case(tmp_path, FILES, artifact_type="memory_dir", artifact_id="memory_dir-001")

    def refuse(_path: Path, _check: object = None) -> str:
        raise OSError(errno.ENOMEM, "Cannot allocate memory")

    monkeypatch.setattr(integrity, "sha256_of_file", refuse)
    monkeypatch.setattr(evidence_target, "sha256_of_file", refuse)

    assert error(context, "read_evidence_file", _read_args())["error_code"] == "E_RESOURCE_EXHAUSTED"

    entry = access_entries(case_dir)[-1]
    assert (entry["event_type"], entry["result_status"], entry["failure_phase"]) == ("evidence_read", "error", "read_failed")
    assert (entry["artifact_id"], entry["relative_path"]) == ("memory_dir-001", "image.raw")


def test_the_check_for_an_absent_path_does_not_turn_out_of_memory_into_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ancestor lookup (``os.scandir``) and the direct ``stat`` both answer ENOMEM / MemoryError with the resource code."""
    target = _target(tmp_path)
    missing = Path(os.path.realpath(target.root)) / "absent" / "file.bin"

    def scandir_without_memory(_path: object) -> None:
        raise OSError(errno.ENOMEM, "Cannot allocate memory")

    monkeypatch.setattr(os, "scandir", scandir_without_memory)
    with pytest.raises(ToolFailure) as from_scandir:
        evidence_target._present(target, missing)  # noqa: SLF001 -- the check under test
    monkeypatch.undo()

    def stat_without_memory(_self: Path, **_kwargs: object) -> None:
        raise MemoryError

    monkeypatch.setattr(Path, "stat", stat_without_memory)
    with pytest.raises(ToolFailure) as from_stat:
        evidence_target._present(target, missing)  # noqa: SLF001
    monkeypatch.undo()

    assert from_scandir.value.error_object.error_code == "E_RESOURCE_EXHAUSTED"
    assert from_stat.value.error_object.error_code == "E_RESOURCE_EXHAUSTED"


def test_no_server_path_reaches_the_reason_of_an_out_of_memory_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An ``OSError`` carries the file it was given and an outer exception may carry more; only the OS's reason is shown, in MCP and in the worker."""
    target = _target(tmp_path)
    secret = str(tmp_path / "secret-directory" / "image.raw")

    def refuse(path: Path, _check: object = None) -> str:
        raise OSError(errno.ENOMEM, "Cannot allocate memory", str(path))

    monkeypatch.setattr(integrity, "sha256_of_file", refuse)
    with pytest.raises(ToolFailure) as caught:
        evidence_target.verify_files(target, [target.root / "image.raw"])
    mcp_text = caught.value.error_object.message + str(caught.value.error_object.details)

    wrapper = RuntimeError(f"E_TOOL_EXEC_FAILED: could not read {secret}")
    wrapper.__cause__ = OSError(errno.ENOMEM, "Cannot allocate memory", secret)
    worker_code, worker_text = _classify_failure(wrapper, tool="windows.vadinfo.VadInfo")
    raw_code, raw_text = _classify_failure(OSError(errno.ENOMEM, "Cannot allocate memory", secret), tool="windows.vadinfo.VadInfo")

    assert "image.raw" not in mcp_text
    assert str(tmp_path) not in mcp_text
    assert (worker_code, raw_code) == (E_RESOURCE_EXHAUSTED, E_RESOURCE_EXHAUSTED)
    assert "secret-directory" not in worker_text + raw_text
    assert "Cannot allocate memory" in worker_text + raw_text
