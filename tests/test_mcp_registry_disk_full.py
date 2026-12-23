# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""DSK-015: a full temporary directory is E_DISK_FULL for query_registry_adhoc, not E_INTERNAL (ADR-0214)."""

from __future__ import annotations

import errno
import json
import tempfile
import types
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.core.failure import DISK_FULL_FREE_BYTES
from atoami.mcp import adhoc_registry
from tests.test_mcp_adhoc_registry import _refused, _setup

if TYPE_CHECKING:
    import pytest

ROOMY = 64 * 1024 * 1024
SCENARIO = {"SOFTWARE": {"--sk": ["Key: Run"]}}


def _recmd_exits_nonzero(*_args: object, **_kwargs: object) -> None:
    message = "E_TOOL_EXEC_FAILED: recmd exited with code 1"
    raise RuntimeError(message)


def _free_space(monkeypatch: pytest.MonkeyPatch, free: int, *, seen: list[Path] | None = None) -> None:
    def usage(path: Path) -> Any:  # noqa: ANN401 -- a shutil.disk_usage stand-in
        if seen is not None:
            seen.append(Path(path))
            assert Path(path).exists() or Path(path).parent.exists()
        return types.SimpleNamespace(total=0, used=0, free=free)

    monkeypatch.setattr("atoami.core.failure.shutil.disk_usage", usage)


def test_recmd_failing_while_the_temp_directory_is_nearly_full_is_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, _ = _setup(tmp_path, SCENARIO)
    seen: list[Path] = []
    _free_space(monkeypatch, DISK_FULL_FREE_BYTES - 1, seen=seen)
    monkeypatch.setattr(adhoc_registry, "run_tool_to_file", _recmd_exits_nonzero)

    body = _refused(context, path="SOFTWARE", mode="search_key", query="Run")

    assert body["error_code"] == "E_DISK_FULL"
    expected = {"location": "temp", "free_bytes": DISK_FULL_FREE_BYTES - 1, "required_free_bytes": DISK_FULL_FREE_BYTES}
    assert {key: body["details"][key] for key in expected} == expected
    assert str(tmp_path) not in json.dumps(body)
    # The probe ran on RECmd's own output directory, while it still existed (it is removed when the request ends).
    assert any(path.name.startswith("atoami-adhoc-") for path in seen)


def test_an_enospc_the_server_saw_in_the_temp_directory_is_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, _ = _setup(tmp_path, SCENARIO)
    _free_space(monkeypatch, ROOMY)

    def _enospc(*_args: object, **kwargs: Any) -> None:  # noqa: ANN401 -- the runner's keyword arguments
        raise OSError(errno.ENOSPC, "No space left on device", str(kwargs["stdout_path"]))

    monkeypatch.setattr(adhoc_registry, "run_tool_to_file", _enospc)

    body = _refused(context, path="SOFTWARE", mode="search_key", query="Run")

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "temp"


def test_a_temp_directory_that_cannot_be_created_is_e_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _, _ = _setup(tmp_path, SCENARIO)
    _free_space(monkeypatch, ROOMY)
    monkeypatch.setattr(tempfile, "tempdir", None)

    def _no_room(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", str(Path(tempfile.gettempdir()) / "atoami-adhoc-x"))

    monkeypatch.setattr(adhoc_registry.tempfile, "TemporaryDirectory", _no_room)

    body = _refused(context, path="SOFTWARE", mode="search_key", query="Run")

    assert body["error_code"] == "E_DISK_FULL"
    assert body["details"]["location"] == "temp"


def test_an_opaque_recmd_exit_with_room_on_the_disk_stays_internal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tool that fails for another reason (or whose cause the server cannot see) is not called a full disk without evidence."""
    context, _, _ = _setup(tmp_path, SCENARIO)
    _free_space(monkeypatch, ROOMY)
    monkeypatch.setattr(adhoc_registry, "run_tool_to_file", _recmd_exits_nonzero)

    assert _refused(context, path="SOFTWARE", mode="search_key", query="Run")["error_code"] == "E_INTERNAL"


def test_an_opaque_recmd_failure_leaves_its_cause_in_the_server_log_while_the_answer_stays_sanitized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The answer says "the server log has the cause", so the log must have it (and the response must not)."""
    context, _, _ = _setup(tmp_path, SCENARIO)
    _free_space(monkeypatch, ROOMY)
    monkeypatch.setattr(adhoc_registry, "run_tool_to_file", _recmd_exits_nonzero)

    with caplog.at_level("ERROR", logger="atoami.mcp.adhoc_registry"):
        body = _refused(context, path="SOFTWARE", mode="search_key", query="Run")

    assert body["error_code"] == "E_INTERNAL"
    assert "exited with code 1" not in body["message"]
    assert "recmd exited with code 1" in caplog.text
