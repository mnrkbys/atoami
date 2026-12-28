# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>

"""A pinned MemProcFS file that was replaced under the same version (docs/design/14-quality-and-ops.md 14.103, RPF)."""

from __future__ import annotations

import errno
import hashlib
import io
import json
from email.message import Message
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError

import pytest

from atoami.tool_setup import _download
from atoami.tool_setup.lock import LockedArtifact
from atoami.tool_setup.replaced import download_pinned_or_replaced
from tests.test_setup_tools_memprocfs import _BASE, _NAMES, _URLS, _archive, _Setup

if TYPE_CHECKING:
    from pathlib import Path

_API = "https://api.github.com/repos/ufrisk/MemProcFS/releases/tags/v5.19"
_KEY = "linux-x86_64"
_OLD = _URLS[_KEY]
_NEW_NAME = _NAMES[_KEY].replace("20261123", "20261124")
_NEW = _BASE + _NEW_NAME
_CONTENT = b"the file that took its place"


def _asset(name: str = _NEW_NAME, content: bytes = _CONTENT, **changes: Any) -> dict[str, Any]:  # noqa: ANN401
    digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    return {"name": name, "browser_download_url": _BASE + name, "digest": digest, **changes}


def _web(monkeypatch: pytest.MonkeyPatch, served: dict[str, bytes | Exception | int]) -> list[str]:
    """Answer each URL with its bytes, its exception or its HTTP status; anything else is 404. Returns the URLs asked."""
    asked: list[str] = []

    def answer(request: Any, *_args: object, **_kwargs: object) -> io.BytesIO:  # noqa: ANN401
        url = request.full_url
        asked.append(url)
        value = served.get(url, 404)
        if isinstance(value, int):
            raise HTTPError(url, value, "refused", Message(), io.BytesIO(b""))
        if isinstance(value, Exception):
            raise value
        response = io.BytesIO(value)
        response.headers = Message()  # type: ignore[attr-defined]
        return response

    monkeypatch.setattr(_download, "urlopen", answer)
    return asked


def _release(*assets: dict[str, Any]) -> bytes:
    return json.dumps({"tag_name": "v5.19", "assets": list(assets)}).encode()


def _pinned(url: str = _OLD, content: bytes = b"pinned") -> LockedArtifact:
    return LockedArtifact(version="5.19.5", url=url, sha256=hashlib.sha256(content).hexdigest())


def _fetch(tmp_path: Path, artifact: LockedArtifact | None = None) -> tuple[str, str] | None:
    return download_pinned_or_replaced(artifact or _pinned(), _KEY, tmp_path / "file", tool="memprocfs")


def test_the_one_later_file_of_the_same_name_is_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RPF-001."""
    others = [
        _asset(_NEW_NAME.replace("5.19.5", "5.19.6")),
        _asset(_NEW_NAME.replace("linux_x64", "linux_aarch64")),
        _asset(_NEW_NAME.replace("20261124", "20261122")),
    ]
    _web(monkeypatch, {_API: _release(*others, _asset()), _NEW: _CONTENT})

    assert _fetch(tmp_path) == (_NEW, hashlib.sha256(_CONTENT).hexdigest())
    assert (tmp_path / "file").read_bytes() == _CONTENT


@pytest.mark.parametrize(
    "assets",
    [
        [],
        [_asset(_NEW_NAME.replace("5.19.5", "5.19.6"))],
        [_asset(_NEW_NAME.replace("linux_x64", "linux_aarch64"))],
        [_asset(_NEW_NAME.replace("20261124", "20261122"))],
        [_asset(), _asset(_NEW_NAME.replace("20261124", "20261125"))],
        [_asset(digest=None)],
        [_asset(digest="sha256:short")],
        [_asset(browser_download_url="https://example.invalid/elsewhere")],
    ],
    ids=["none", "version", "platform", "older", "two", "no-digest", "bad-digest", "other-url"],
)
def test_no_usable_file_leaves_the_pinned_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, assets: list[dict[str, Any]]) -> None:
    """RPF-002."""
    asked = _web(monkeypatch, {_API: _release(*assets)})

    with pytest.raises(RuntimeError) as raised:
        _fetch(tmp_path)

    message = str(raised.value)
    assert message.startswith(f"E_SETUP_DOWNLOAD_FAILED: {_OLD}: HTTP 404 ")
    assert "setup-tools pin --tool memprocfs" in message
    assert "Looking for" not in message
    assert asked == [_OLD, _API]


@pytest.mark.parametrize("failure", [403, URLError("no route")], ids=["api-refused", "connection"])
@pytest.mark.parametrize("where", [_API, _NEW], ids=["listing", "file"])
def test_a_failed_search_is_added_to_the_pinned_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, where: str, failure: int | Exception) -> None:
    """RPF-003."""
    served: dict[str, bytes | Exception | int] = {_API: _release(_asset()), _NEW: _CONTENT}
    served[where] = failure
    _web(monkeypatch, served)

    with pytest.raises(RuntimeError) as raised:
        _fetch(tmp_path)

    message = str(raised.value)
    assert message.startswith(f"E_SETUP_DOWNLOAD_FAILED: {_OLD}: HTTP 404 ")
    assert f"Looking for a file that replaced it failed: {where}" in message


def test_a_404_only_written_in_a_connection_error_asks_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RPF-005."""
    asked = _web(monkeypatch, {_OLD: URLError("HTTP 404 from connection middleware")})

    with pytest.raises(RuntimeError, match="connection middleware"):
        _fetch(tmp_path)

    assert asked == [_OLD]


@pytest.mark.parametrize("answer", [b'{"tag_name": "v5.19"}', b'{"assets": "none"}', b"[]", b"not json"])
def test_a_malformed_release_answer_is_a_failed_search(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: bytes) -> None:
    """RPF-003."""
    _web(monkeypatch, {_API: answer})

    with pytest.raises(RuntimeError) as raised:
        _fetch(tmp_path)

    message = str(raised.value)
    assert message.startswith(f"E_SETUP_DOWNLOAD_FAILED: {_OLD}: HTTP 404 ")
    assert "Looking for a file that replaced it failed: " in message


def test_a_full_disk_while_writing_the_replacement_stays_as_it_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RPF-003: the destination's error is not turned into a download failure."""
    _web(monkeypatch, {_API: _release(_asset())})

    real = _download.download_file
    written: list[str] = []

    def full(url: str, target: Path) -> None:
        if url != _NEW:
            real(url, target)
            return
        written.append(url)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(_download, "download_file", full)

    with pytest.raises(OSError, match="No space left"):
        _fetch(tmp_path)

    assert written == [_NEW]


def test_a_replacement_that_differs_from_its_digest_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RPF-004."""
    _web(monkeypatch, {_API: _release(_asset()), _NEW: b"something else"})

    with pytest.raises(RuntimeError, match="E_SETUP_DIGEST_MISMATCH"):
        _fetch(tmp_path)


@pytest.mark.parametrize(
    ("answer", "code"),
    [(500, "E_SETUP_DOWNLOAD_FAILED"), (b"changed content", "E_SETUP_DIGEST_MISMATCH")],
)
def test_another_failure_of_the_pinned_file_asks_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: bytes | int, code: str) -> None:
    """RPF-005."""
    asked = _web(monkeypatch, {_OLD: answer})

    with pytest.raises(RuntimeError, match=code):
        _fetch(tmp_path)

    assert asked == [_OLD]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid/tool-20261123.zip",
        _BASE + "snapshot-20261123.tar.gz",
        _BASE + _NAMES[_KEY].replace("5.19.5", "5.19.4"),
        _BASE + _NAMES[_KEY].replace("linux_x64", "linux_aarch64"),
    ],
    ids=["not-github", "other-name", "other-version", "other-platform"],
)
def test_a_url_that_does_not_name_the_locked_release_file_asks_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str) -> None:
    """RPF-007."""
    asked = _web(monkeypatch, {})

    with pytest.raises(RuntimeError, match="HTTP 404"):
        _fetch(tmp_path, _pinned(url))

    assert asked == [url]


def test_an_install_from_a_replacement_says_so_and_leaves_the_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """RPF-001."""
    download_file = _download.download_file
    setup = _Setup(tmp_path, monkeypatch)
    monkeypatch.setattr(_download, "download_file", download_file)  # the web below answers, not the set-up's fake
    content = _archive(_KEY)
    _web(monkeypatch, {_API: _release(_asset(content=content)), _NEW: content})
    lock_before = (tmp_path / "setup-tools.lock.yaml").read_bytes()

    result = setup.install()

    record = result.artifacts[0].as_json()
    assert record["url"] == _NEW
    assert record["replaces"] == {"url": _OLD, "sha256": hashlib.sha256(content).hexdigest()}
    assert json.loads((setup.venv / "atoami-replaced-pin.json").read_text(encoding="utf-8")) == record
    assert f"W_SETUP_PINNED_FILE_REPLACED: memprocfs: {_NAMES[_KEY]} is gone; installed {_NEW_NAME}" in capsys.readouterr().err
    assert (tmp_path / "setup-tools.lock.yaml").read_bytes() == lock_before


def test_an_install_of_the_pinned_file_records_no_replacement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """RPF-006."""
    setup = _Setup(tmp_path, monkeypatch)

    result = setup.install()

    assert "replaces" not in result.artifacts[0].as_json()
    assert not (setup.venv / "atoami-replaced-pin.json").exists()
    assert "W_SETUP_PINNED_FILE_REPLACED" not in capsys.readouterr().err
