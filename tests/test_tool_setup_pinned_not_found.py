# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A pinned file that answers 404 says what to do next (docs/design/11-entrypoints.md「`setup-tools`仕様」)."""

from __future__ import annotations

from email.message import Message
from typing import TYPE_CHECKING, NoReturn
from urllib.error import HTTPError

import pytest

from atoami.tool_setup import _download

if TYPE_CHECKING:
    from pathlib import Path

URL = "https://example.invalid/tool.zip"


def _answer(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    def refuse(*_args: object, **_kwargs: object) -> NoReturn:
        raise HTTPError(URL, status, "refused", Message(), None)

    monkeypatch.setattr(_download, "urlopen", refuse)


def test_a_pinned_file_that_is_gone_says_what_to_do(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """DLF-001."""
    _answer(monkeypatch, 404)

    with pytest.raises(RuntimeError) as raised:
        _download.download_verified(URL, tmp_path / "tool.zip", expected_sha256="0" * 64, tool="memprocfs")

    message = str(raised.value)
    assert message.startswith(f"E_SETUP_DOWNLOAD_FAILED: {URL}: HTTP 404 refused. ")
    assert "Update AtoAmi" in message
    assert "`atoami setup-tools pin --tool memprocfs`" in message
    assert "--setup-lock or --setup-config" in message


@pytest.mark.parametrize("status", [403, 500])
def test_another_failure_of_a_pinned_file_is_reported_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int) -> None:
    """DLF-002."""
    _answer(monkeypatch, status)

    with pytest.raises(RuntimeError) as raised:
        _download.download_pinned(URL, tmp_path / "tool.zip", tool="eztools")

    assert str(raised.value) == f"E_SETUP_DOWNLOAD_FAILED: {URL}: HTTP {status} refused"


def test_a_file_the_lock_does_not_pin_gets_no_advice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """DLF-003: ``pin`` itself and the YARA Forge download have no pin to move."""
    _answer(monkeypatch, 404)

    with pytest.raises(RuntimeError) as raised:
        _download.download_file(URL, tmp_path / "tool.zip")

    assert str(raised.value) == f"E_SETUP_DOWNLOAD_FAILED: {URL}: HTTP 404 refused"
