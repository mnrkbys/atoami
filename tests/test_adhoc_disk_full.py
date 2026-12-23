# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""DSK-016: an ad-hoc job that a full disk stops ends E_DISK_FULL with the place, and without a path (ADR-0214)."""

from __future__ import annotations

import errno
import json
import os
import tempfile
import types
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core.adhoc_jobs import read_job
from atoami.core.failure import pyinstaller_temp_directory
from atoami.runners.memory import adhoc_worker
from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.test_adhoc_worker import _accept, _entries, _fake_vol, _memory_case, _run

if TYPE_CHECKING:
    from pathlib import Path

ROOMY = 64 * 1024 * 1024


def _space(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    monkeypatch.setattr("atoami.core.failure.shutil.disk_usage", lambda _path: types.SimpleNamespace(total=0, used=0, free=free))


def _failing_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception) -> tuple[Path, Any]:
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": []})
    _accept(case_dir, "op-1")

    def broken(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(adhoc_worker, "resolve_job_inputs", broken)
    return case_dir, _run(case_dir, "op-1", tmp_path, vol)


@pytest.mark.parametrize("place", ["case", "temp"])
def test_an_enospc_names_the_place_of_the_file_it_failed_to_write_and_the_record_carries_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    _space(monkeypatch, ROOMY)
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    where = (tmp_path / "cases" / "x.part") if place == "case" else (temp / "x.part")

    case_dir, result = _failing_job(tmp_path, monkeypatch, OSError(errno.ENOSPC, "No space left on device", str(where)))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    finish = _entries(case_dir, "op-1")[-1]
    assert (finish[0], finish[1], finish[2]) == ("adhoc_analysis_finish", "failed", "E_DISK_FULL")
    assert finish[3] is not None
    assert finish[3]["location"] == place
    assert str(tmp_path) not in json.dumps(finish)
    assert read_job(case_dir, "op-1")["error_code"] == "E_DISK_FULL"


def test_a_tool_that_failed_with_a_place_below_the_threshold_is_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _space(monkeypatch, 1024)

    case_dir, result = _failing_job(tmp_path, monkeypatch, RuntimeError("E_TOOL_EXEC_FAILED: vol exited with code 1"))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    assert _entries(case_dir, "op-1")[-1][3]["location"] == "case"


def test_a_tool_that_failed_with_room_on_the_disk_keeps_its_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _space(monkeypatch, ROOMY)

    _, result = _failing_job(tmp_path, monkeypatch, RuntimeError("E_TOOL_EXEC_FAILED: vol exited with code 1"))

    assert result.error_code == "E_TOOL_EXEC_FAILED"


def test_a_finish_that_job_json_cannot_take_for_want_of_space_is_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Today this is E_INTERNAL with the exception's text (a path); the space failure is the operator's to fix."""
    _space(monkeypatch, ROOMY)
    case_dir, _ = _memory_case(tmp_path)
    vol = _fake_vol(tmp_path, monkeypatch, {"pidfile": str(tmp_path / "pid"), "rows": []})
    _accept(case_dir, "op-1")

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", str(case_dir / "job.json"))

    monkeypatch.setattr(adhoc_worker, "_write_finish_fields", full)
    result = _run(case_dir, "op-1", tmp_path, vol)

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    assert str(tmp_path) not in json.dumps(_entries(case_dir, "op-1")[-1])


def test_an_opaque_tool_failure_does_not_blame_a_temp_directory_it_does_not_write_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A job tool writes its output in the case: a full ``/tmp`` nobody wrote to is not the cause of its failure."""
    temp = tmp_path / "tmp"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(
        "atoami.core.failure.shutil.disk_usage",
        lambda path: types.SimpleNamespace(total=0, used=0, free=1024 if str(path) == str(temp) else ROOMY),
    )

    _, result = _failing_job(tmp_path, monkeypatch, RuntimeError("E_TOOL_EXEC_FAILED: vol exited with code 1"))

    assert result.error_code == "E_TOOL_EXEC_FAILED"


def test_no_usable_temp_directory_does_not_hide_the_enospc_from_the_finish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def none_usable() -> str:
        raise FileNotFoundError(errno.ENOENT, "No usable temporary directory found")

    monkeypatch.setattr(tempfile, "gettempdir", none_usable)
    _space(monkeypatch, ROOMY)

    case_dir, result = _failing_job(tmp_path, monkeypatch, OSError(errno.ENOSPC, "No space left on device"))

    assert (result.end, result.error_code) == (AdhocJobEnd.FAILED, "E_DISK_FULL")
    assert _entries(case_dir, "op-1")[-1][3]["location"] == "case"


# --- capa and FLOSS unpack themselves into a temp directory at every start (ADR-0216) -------------------------------------


_PYI = "E_TOOL_EXEC_FAILED: capa version exited with code 255: [PYI-1:ERROR] Failed to extract x.so: decompression resulted in return code -1!"


def _low(monkeypatch: pytest.MonkeyPatch, *directories: Path) -> None:
    """Only the named directories are nearly full."""
    full = {str(directory) for directory in directories}
    monkeypatch.setattr(
        "atoami.core.failure.shutil.disk_usage",
        lambda path: types.SimpleNamespace(total=0, used=0, free=1024 if str(path) in full else ROOMY),
    )


#: The variable the bootloader reads first, and the one it falls back to, on this platform.
_PRIMARY = "TMP" if os.name == "nt" else "TMPDIR"
_SECONDARY = "TEMP"


def _bootloader_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """A case directory, the directory the bootloader will use (its first variable), and another one only Python's ``tempfile`` uses."""
    case = tmp_path / "case"
    unpack = tmp_path / "unpack"
    python_temp = tmp_path / "python-temp"
    for directory in (case, unpack, python_temp):
        directory.mkdir()
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(_PRIMARY, str(unpack))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(python_temp))
    return case, unpack, python_temp


@pytest.mark.parametrize("tool", ["capa.scan", "floss.strings"])
def test_a_failed_unpacking_tool_with_a_full_unpack_directory_is_e_disk_full_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, unpack)
    details: dict[str, Any] = {}

    code, message = adhoc_worker._classify_failure(RuntimeError(_PYI), tool=tool, case_dir=case, details=details)  # noqa: SLF001

    assert code == "E_DISK_FULL"
    assert details == {"location": "temp"}
    assert str(tmp_path) not in message
    assert "Failed to extract" not in message


def test_the_criterion_is_the_space_not_the_tools_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, unpack)

    code, _ = adhoc_worker._classify_failure(RuntimeError("E_TOOL_EXEC_FAILED: capa exited with code 2: unrelated"), tool="capa.scan", case_dir=case)  # noqa: SLF001

    assert code == "E_DISK_FULL"


def test_the_same_output_with_room_in_the_unpack_directory_stays_a_tool_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also what a transient exhaustion that recovered before the probe looks like."""
    case, _, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch)

    assert adhoc_worker._classify_failure(RuntimeError(_PYI), tool="capa.scan", case_dir=case)[0] == "E_TOOL_EXEC_FAILED"  # noqa: SLF001


def test_a_full_directory_the_bootloader_does_not_choose_is_not_the_cause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's Python temp directory can be full while ``TMPDIR`` (the bootloader's first choice) has room."""
    case, _, python_temp = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, python_temp)

    assert adhoc_worker._classify_failure(RuntimeError(_PYI), tool="capa.scan", case_dir=case)[0] == "E_TOOL_EXEC_FAILED"  # noqa: SLF001


def test_with_tmpdir_unset_the_bootloader_unpacks_under_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case, _, _ = _bootloader_env(tmp_path, monkeypatch)
    alternate = tmp_path / "alternate"
    alternate.mkdir()
    monkeypatch.delenv(_PRIMARY)
    monkeypatch.setenv(_SECONDARY, str(alternate))
    _low(monkeypatch, alternate)

    assert adhoc_worker._classify_failure(RuntimeError(_PYI), tool="floss.strings", case_dir=case)[0] == "E_DISK_FULL"  # noqa: SLF001


def test_with_both_places_low_and_no_file_named_the_unpacking_tool_answers_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, unpack, case)
    details: dict[str, Any] = {}

    adhoc_worker._classify_failure(RuntimeError(_PYI), tool="capa.scan", case_dir=case, details=details)  # noqa: SLF001

    assert details["location"] == "temp"


def test_a_named_enospc_outranks_the_heuristic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, unpack, case)
    details: dict[str, Any] = {}
    named = OSError(errno.ENOSPC, "No space left on device", str(case / "output.json"))

    code, _ = adhoc_worker._classify_failure(named, tool="capa.scan", case_dir=case, details=details)  # noqa: SLF001

    assert code == "E_DISK_FULL"
    assert details["location"] == "case"


def test_other_tools_do_not_probe_the_unpack_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, unpack)

    code, _ = adhoc_worker._classify_failure(RuntimeError(_PYI), tool="yara_x.scan", case_dir=case)  # noqa: SLF001

    assert code == "E_TOOL_EXEC_FAILED"


def test_the_bootloaders_windows_order_is_tmp_then_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = tmp_path / "tmp"
    second = tmp_path / "temp"
    first.mkdir()
    second.mkdir()
    monkeypatch.setenv("TMP", str(first))
    monkeypatch.setenv("TEMP", str(second))

    assert pyinstaller_temp_directory(windows=True) == first
    monkeypatch.setenv("TMP", str(tmp_path / "absent"))
    assert pyinstaller_temp_directory(windows=True) == second


def test_a_root_where_the_bootloader_cannot_make_its_directory_is_skipped_like_the_bootloader_skips_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path with no room for the ``_MEI`` suffix is writable and still not where the tool unpacks: it falls to the next root."""
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    alternate = tmp_path / "alternate"
    alternate.mkdir()
    monkeypatch.setenv("TEMP", str(alternate))
    monkeypatch.setenv("TMPDIR", str(unpack))
    real_mkdtemp = tempfile.mkdtemp

    def mkdtemp(*args: Any, **kwargs: Any) -> str:  # noqa: ANN401 -- tempfile.mkdtemp's own signature
        if str(kwargs.get("dir")) == str(unpack):
            raise OSError(errno.ENAMETOOLONG, "File name too long")
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr("atoami.core.failure.tempfile.mkdtemp", mkdtemp)
    _low(monkeypatch, unpack)  # the skipped root is full: it must not be blamed

    if os.name != "nt":
        assert pyinstaller_temp_directory() == alternate
    assert adhoc_worker._classify_failure(RuntimeError(_PYI), tool="capa.scan", case_dir=case)[0] == "E_TOOL_EXEC_FAILED"  # noqa: SLF001


def test_a_root_where_making_the_directory_runs_out_of_space_is_skipped_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both pinned Linux binaries move to the next root when creating their directory fails with ENOSPC, and then run fine."""
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    alternate = tmp_path / "alternate"
    alternate.mkdir()
    monkeypatch.setenv("TEMP", str(alternate))
    _low(monkeypatch, unpack)
    real_mkdtemp = tempfile.mkdtemp

    def mkdtemp(*args: Any, **kwargs: Any) -> str:  # noqa: ANN401 -- tempfile.mkdtemp's own signature
        if str(kwargs.get("dir")) == str(unpack):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr("atoami.core.failure.tempfile.mkdtemp", mkdtemp)

    assert pyinstaller_temp_directory() == alternate
    assert adhoc_worker._classify_failure(RuntimeError(_PYI), tool="capa.scan", case_dir=case)[0] == "E_TOOL_EXEC_FAILED"  # noqa: SLF001


def test_with_no_root_the_bootloader_can_use_the_opaque_exit_keeps_the_tool_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The unknown policy: nothing to probe, so nothing is blamed on the temp directory (the case is probed as for any tool)."""
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch, unpack)

    def mkdtemp(*_args: object, **_kwargs: object) -> str:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr("atoami.core.failure.tempfile.mkdtemp", mkdtemp)

    assert pyinstaller_temp_directory() is None
    assert adhoc_worker._classify_failure(RuntimeError(_PYI), tool="capa.scan", case_dir=case)[0] == "E_TOOL_EXEC_FAILED"  # noqa: SLF001


def test_a_named_enospc_under_a_configured_root_still_names_it_when_a_fresh_probe_fails_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch)

    def mkdtemp(*_args: object, **_kwargs: object) -> str:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("atoami.core.failure.tempfile.mkdtemp", mkdtemp)
    details: dict[str, Any] = {}
    named = OSError(errno.ENOSPC, "No space left on device", str(unpack / "_MEIabc" / "lib.so"))

    code, _ = adhoc_worker._classify_failure(named, tool="capa.scan", case_dir=case, details=details)  # noqa: SLF001

    assert code == "E_DISK_FULL"
    assert details["location"] == "temp"


def test_a_named_enospc_under_the_unpack_root_is_temp_whatever_the_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The root the bootloader chose attributes a failed file by name, though it is not Python's temp directory."""
    case, unpack, _ = _bootloader_env(tmp_path, monkeypatch)
    _low(monkeypatch)
    details: dict[str, Any] = {}
    named = OSError(errno.ENOSPC, "No space left on device", str(unpack / "_MEIabc" / "lib.so"))

    code, _ = adhoc_worker._classify_failure(named, tool="floss.strings", case_dir=case, details=details)  # noqa: SLF001

    assert code == "E_DISK_FULL"
    assert details["location"] == "temp"
