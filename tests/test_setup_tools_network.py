# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101, S105, PLR0913
"""STL-055..059: how setup-tools reports a failed fetch, and where the GitHub token goes (docs/design/11, 14.7, ADR-0111).

Nothing leaves the machine: the failures come from a local HTTP server or from a stand-in ``urlopen``, and the token is a made-up value.
"""

from __future__ import annotations

import errno
import http.client
import io
import socket
import ssl
import threading
import urllib.error
import urllib.request
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Self

import pytest

from atoami.cli import main
from atoami.tool_setup import _download
from atoami.tool_setup._download import GITHUB_TOKEN_ENV, download_file, fetch_json_document, fetch_latest_github_release

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

#: A value that must never show up in anything setup-tools says.
TOKEN = "github_pat_FAKE0123456789abcdefSECRET"
API_RELEASE_URL = "https://github.com/BurntSushi/ripgrep/releases"
API_URL = "https://api.github.com/repos/BurntSushi/ripgrep/releases/latest"


@pytest.fixture(autouse=True)
def _no_ambient_tokens_or_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    """No token from the machine running the tests, and no proxy between the tests and their local servers."""
    for name in (GITHUB_TOKEN_ENV, "GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")


# --- a local server whose answers a test chooses -----------------------------------------------------------------------


class _Server:
    """A throwaway HTTP server: ``answers[path]`` is ``(status, headers, body)``; every request's path and headers are recorded."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.seen: list[tuple[str, dict[str, str]]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 -- the name http.server dispatches on
                owner.seen.append((self.path, dict(self.headers)))
                status, headers, body = owner.answers.get(self.path, (404, {}, b"not here"))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server() -> Iterator[_Server]:
    instance = _Server()
    yield instance
    instance.close()


# --- STL-055: a failed fetch is E_SETUP_DOWNLOAD_FAILED ----------------------------------------------------------------


class _Sink:
    """Where a download is written, kept out of the way of the test's own files."""

    def write_bytes(self, data: bytes) -> int:
        return len(data)


_SINK = _Sink()


def _github_release_at(url: str) -> object:
    """``fetch_latest_github_release`` fetches the API URL it derives; this fetches the URL it is told, through the same path."""
    return _download._fetch_bytes(url, timeout=5)  # noqa: SLF001 -- the one function every fetch goes through


_FETCHES: dict[str, Callable[[str], object]] = {
    "download_file": lambda url: download_file(url, _SINK),
    "github_release": _github_release_at,
    "json_document": fetch_json_document,
}


@pytest.mark.parametrize("fetch", sorted(_FETCHES))
@pytest.mark.parametrize(("status", "reason"), [(404, "Not Found"), (500, "Internal Server Error")])
def test_an_http_error_is_a_download_failure_naming_the_url_and_the_status(server: _Server, fetch: str, status: int, reason: str) -> None:
    server.answers["/x"] = (status, {}, b"no")

    with pytest.raises(RuntimeError) as failure:
        _FETCHES[fetch](server.url("/x"))

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {server.url('/x')}: HTTP {status} {reason}"


def test_a_refused_connection_is_a_download_failure_naming_the_url_and_the_reason() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}/x"

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_DOWNLOAD_FAILED: {url}: .+") as failure:
        download_file(url, _SINK)  # type: ignore[arg-type]

    assert "Traceback" not in str(failure.value)


def test_a_timeout_is_a_download_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_args: object, **_kwargs: object) -> object:
        message = "timed out"
        raise TimeoutError(message)

    monkeypatch.setattr(_download, "urlopen", slow)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: https://example\.invalid/a: timed out$"):
        download_file("https://example.invalid/a", _SINK)  # type: ignore[arg-type]


def test_a_body_that_stops_part_way_is_a_download_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class Truncated:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")

    monkeypatch.setattr(_download, "urlopen", lambda *_a, **_k: Truncated())

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: https://example\.invalid/a: .*Connection reset"):
        download_file("https://example.invalid/a", _SINK)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "error",
    [ssl.SSLError(1, "TLS read failure"), OSError(errno.EIO, "Input/output error"), http.client.IncompleteRead(b"par", 10)],
    ids=["tls", "os-error", "incomplete-read"],
)
def test_a_failed_read_of_the_response_is_a_download_failure_whatever_kind_of_error_it_is(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    """The read of the body is inside the network boundary, so a TLS or other OS-level failure there is not a traceback."""

    class Failing:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            raise error

    monkeypatch.setattr(_download, "urlopen", lambda *_a, **_k: Failing())

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: https://example\.invalid/a: ") as failure:
        download_file("https://example.invalid/a", _SINK)  # type: ignore[arg-type]

    assert "Traceback" not in str(failure.value)


def test_a_full_disk_where_the_download_is_written_stays_a_full_disk(server: _Server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only what the network does is converted; writing the result is the file system's."""
    server.answers["/x"] = (200, {}, b"payload")

    def no_space(self: Path, _data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device", str(self))

    monkeypatch.setattr(type(tmp_path), "write_bytes", no_space)

    with pytest.raises(OSError, match="No space left") as failure:
        download_file(server.url("/x"), tmp_path / "out")

    assert failure.value.errno == errno.ENOSPC
    assert not isinstance(failure.value, RuntimeError)


def _http_error(url: str, code: int, reason: str, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    message = Message()
    for name, value in (headers or {}).items():
        message[name] = value
    return urllib.error.HTTPError(url, code, reason, message, io.BytesIO(b""))


def _raising(error: BaseException, seen: list[object] | None = None) -> Callable[..., object]:
    def urlopen(request: object, **_kwargs: object) -> object:
        if seen is not None:
            seen.append(request)
        raise error

    return urlopen


_LOCK_ARGS = ["--setup-config", "config/setup-tools.yaml"]


def _pin_ripgrep(tmp_path: Path) -> int:
    return main(
        [
            "setup-tools",
            "pin",
            "--tool",
            "rg",
            *_LOCK_ARGS,
            "--setup-lock",
            str(tmp_path / "setup-tools.lock.yaml"),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )


def test_pin_ends_a_failed_fetch_in_an_error_line_and_leaves_the_lock_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """STL-055 through the command: exit code 1, one ERROR line with the URL and status, no traceback, no lock."""
    monkeypatch.setattr(_download, "urlopen", _raising(_http_error(API_URL, 500, "Internal Server Error")))

    assert _pin_ripgrep(tmp_path) == 1

    captured = capsys.readouterr()
    assert f"ERROR: E_SETUP_DOWNLOAD_FAILED: {API_URL}: HTTP 500 Internal Server Error" in captured.err
    assert "Traceback" not in captured.err
    assert not (tmp_path / "setup-tools.lock.yaml").exists()


# --- STL-056: a rate limit says so --------------------------------------------------------------------------------------

_RESET = "1798761600"  # 2027-01-01T00:00:00Z


@pytest.mark.parametrize("code", [403, 429])
def test_a_rate_limit_refusal_gives_the_reset_time_in_utc_and_the_token_variable(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    error = _http_error(API_URL, code, "rate limit exceeded", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": _RESET})
    monkeypatch.setattr(_download, "urlopen", _raising(error))

    with pytest.raises(RuntimeError) as failure:
        fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    message = str(failure.value)
    assert message.startswith(f"E_SETUP_DOWNLOAD_FAILED: {API_URL}: HTTP {code} rate limit exceeded")
    assert "until 2027-01-01T00:00:00Z" in message
    assert GITHUB_TOKEN_ENV in message


def test_a_403_that_is_not_a_rate_limit_gets_no_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    error = _http_error(API_URL, 403, "Forbidden", {"X-RateLimit-Remaining": "12", "X-RateLimit-Reset": _RESET})
    monkeypatch.setattr(_download, "urlopen", _raising(error))

    with pytest.raises(RuntimeError) as failure:
        fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {API_URL}: HTTP 403 Forbidden"


def test_a_rate_limit_without_a_usable_reset_still_gives_the_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    error = _http_error(API_URL, 403, "rate limit exceeded", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "soon"})
    monkeypatch.setattr(_download, "urlopen", _raising(error))

    with pytest.raises(RuntimeError, match=GITHUB_TOKEN_ENV) as failure:
        fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert " until " not in str(failure.value)


def test_a_rate_limit_outside_the_github_api_gets_no_github_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://example.invalid/releases.json"
    error = _http_error(url, 429, "Too Many Requests", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": _RESET})
    monkeypatch.setattr(_download, "urlopen", _raising(error))

    with pytest.raises(RuntimeError) as failure:
        fetch_json_document(url)

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {url}: HTTP 429 Too Many Requests"


# --- a body that is not JSON ---------------------------------------------------------------------------------------------

_UNPARSEABLE = [
    b"<html>proxy error</html>",  # a body JSON as served cannot read
    b"--- not json ---",
    b"\xff\xfe\x00not utf-8\x80",  # not even a UTF-8 string
]


def _serving(body: bytes) -> Callable[..., object]:
    class Answer:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            return body

    def urlopen(_request: object, **_kwargs: object) -> Answer:
        return Answer()

    return urlopen


@pytest.mark.parametrize("body", _UNPARSEABLE, ids=["html", "text", "not-utf-8"])
@pytest.mark.parametrize(
    "call",
    [lambda: fetch_latest_github_release(API_RELEASE_URL, tool_key="rg"), lambda: fetch_json_document(API_URL)],
    ids=["github-release", "json-document"],
)
def test_a_body_that_is_not_json_fails_as_a_failed_fetch_naming_the_url_only(
    monkeypatch: pytest.MonkeyPatch, body: bytes, call: Callable[[], object]
) -> None:
    """E_SETUP_DOWNLOAD_FAILED, never a bare decode error, and the refused body stays out of the message."""
    monkeypatch.setattr(_download, "urlopen", _serving(body))

    with pytest.raises(RuntimeError) as failure:
        call()

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {API_URL}: did not serve valid JSON"
    assert "proxy error" not in str(failure.value)
    assert "proxy error" not in repr(failure.value.__cause__)


@pytest.mark.parametrize("body", [b"[1,2]", b'"a string"'], ids=["array", "scalar"])
@pytest.mark.parametrize(
    "call",
    [lambda: fetch_latest_github_release(API_RELEASE_URL, tool_key="rg"), lambda: fetch_json_document(API_URL)],
    ids=["github-release", "json-document"],
)
def test_a_json_body_that_is_not_an_object_fails_the_same_way(monkeypatch: pytest.MonkeyPatch, body: bytes, call: Callable[[], object]) -> None:
    monkeypatch.setattr(_download, "urlopen", _serving(body))

    with pytest.raises(RuntimeError) as failure:
        call()

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {API_URL}: did not serve valid JSON"


# --- STL-057: where the token goes --------------------------------------------------------------------------------------


def _recorded_requests(monkeypatch: pytest.MonkeyPatch) -> list[urllib.request.Request]:
    seen: list[urllib.request.Request] = []

    class Answer:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def read(self) -> bytes:
            return b"{}"

    def urlopen(request: urllib.request.Request, **_kwargs: object) -> Answer:
        seen.append(request)
        return Answer()

    monkeypatch.setattr(_download, "urlopen", urlopen)
    return seen


def test_the_token_goes_with_the_release_metadata_request_and_with_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only ``pin``'s release lookup asks for it; every other fetch is anonymous, even one served from ``api.github.com``."""
    monkeypatch.setenv(GITHUB_TOKEN_ENV, TOKEN)
    seen = _recorded_requests(monkeypatch)

    fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")  # the release metadata
    download_file("https://api.github.com/repos/BurntSushi/ripgrep/tarball/15.2.0", _SINK)  # type: ignore[arg-type]  # an artifact, from the API host
    fetch_json_document(API_URL)  # other metadata, from the API host
    download_file("https://github.com/BurntSushi/ripgrep/releases/download/15.2.0/ripgrep.zip", _SINK)  # type: ignore[arg-type]
    fetch_json_document("https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json")

    carried = [request.full_url for request in seen if request.has_header("Authorization")]
    assert carried == [API_URL]
    assert seen[0].get_header("Authorization") == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/BurntSushi/ripgrep/releases/latest",
        "https://example.invalid/releases.json",
        "https://api.github.com.example.invalid/repos/x",  # a name that only begins like the API's
        "http://api.github.com/repos/x",  # not https
        "https://api.github.com:8443/repos/x",  # not the API's own port
    ],
)
def test_even_a_request_that_asks_for_the_token_sends_it_only_to_the_github_api(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    monkeypatch.setenv(GITHUB_TOKEN_ENV, TOKEN)
    seen = _recorded_requests(monkeypatch)

    _download._fetch_bytes(url, timeout=5, authenticated=True)  # noqa: SLF001 -- the one function every fetch goes through

    assert not seen[0].has_header("Authorization")


@pytest.mark.parametrize("value", [None, "", "   ", "\n"])
def test_an_unset_or_empty_token_is_not_sent(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is not None:
        monkeypatch.setenv(GITHUB_TOKEN_ENV, value)
    seen = _recorded_requests(monkeypatch)

    fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert not seen[0].has_header("Authorization")


def test_the_general_purpose_token_names_are_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    seen = _recorded_requests(monkeypatch)

    fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert not seen[0].has_header("Authorization")


def test_the_token_does_not_follow_a_redirect_to_another_host(server: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    """``urllib`` copies a header added with ``add_header`` across a redirect, another host included; this one is not copied.

    The real redirect handler runs against two local servers, one standing in for ``api.github.com``.
    """
    other = _Server()
    try:
        server.answers["/repos"] = (302, {"Location": other.url("/elsewhere")}, b"")
        other.answers["/elsewhere"] = (200, {}, b"{}")
        monkeypatch.setenv(GITHUB_TOKEN_ENV, TOKEN)
        api = server.url("/repos")
        monkeypatch.setattr(_download, "_is_github_api", lambda url: url == api)

        assert _download._fetch_bytes(api, timeout=5, authenticated=True) == b"{}"  # noqa: SLF001 -- the one function every fetch goes through

        assert server.seen[0][1].get("Authorization") == f"Bearer {TOKEN}"
        assert other.seen, "the redirect was not followed"
        assert "Authorization" not in other.seen[0][1]
    finally:
        other.close()


# --- STL-058: the value is shown nowhere --------------------------------------------------------------------------------


def test_a_rejected_token_is_named_by_its_variable_and_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(GITHUB_TOKEN_ENV, TOKEN)
    monkeypatch.setattr(_download, "urlopen", _raising(_http_error(API_URL, 401, "Unauthorized")))

    with pytest.raises(RuntimeError) as failure:
        fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {API_URL}: HTTP 401 Unauthorized; GitHub did not accept the token in {GITHUB_TOKEN_ENV}"
    assert TOKEN not in str(failure.value)


def test_a_401_without_a_token_is_not_blamed_on_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_download, "urlopen", _raising(_http_error(API_URL, 401, "Unauthorized")))

    with pytest.raises(RuntimeError) as failure:
        fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert str(failure.value) == f"E_SETUP_DOWNLOAD_FAILED: {API_URL}: HTTP 401 Unauthorized"


@pytest.mark.parametrize(
    "error",
    [
        _http_error(API_URL, 500, "Internal Server Error"),
        _http_error(API_URL, 403, "rate limit exceeded", {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": _RESET}),
        urllib.error.URLError("Name or service not known"),
        TimeoutError("timed out"),
    ],
    ids=["500", "rate-limit", "unreachable", "timeout"],
)
def test_the_token_is_in_no_message_output_or_chained_exception_of_a_failed_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: BaseException
) -> None:
    """Every place the failure can be read: the printed error (standard error and output, with the verbose log on) and the exception chain."""
    monkeypatch.setenv(GITHUB_TOKEN_ENV, TOKEN)
    monkeypatch.setattr(_download, "urlopen", _raising(error))

    with pytest.raises(RuntimeError) as chained:
        fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")
    link: BaseException | None = chained.value
    while link is not None:
        assert TOKEN not in str(link)
        assert TOKEN not in repr(link)
        link = link.__cause__ or link.__context__

    rc = main(
        [
            "setup-tools",
            "pin",
            "--tool",
            "rg",
            "--verbose-setup-logs",
            *_LOCK_ARGS,
            "--setup-lock",
            str(tmp_path / "setup-tools.lock.yaml"),
            "--volatility3-requirements",
            str(tmp_path / "volatility3-requirements.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )

    captured = capsys.readouterr()
    assert rc == 1
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err
    assert "Traceback" not in captured.err


# --- STL-059: a token that cannot be a header value ---------------------------------------------------------------------


@pytest.mark.parametrize("value", [f"  {TOKEN}  ", f"\t{TOKEN}\r\n"], ids=["spaces", "tab-and-newline"])
def test_whitespace_around_the_token_is_removed_and_the_token_is_sent(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(GITHUB_TOKEN_ENV, value)
    seen = _recorded_requests(monkeypatch)

    fetch_latest_github_release(API_RELEASE_URL, tool_key="rg")

    assert seen[0].get_header("Authorization") == f"Bearer {TOKEN}"


_BAD = {
    "inner-space": f"{TOKEN[:10]} {TOKEN[10:]}",
    "inner-newline": f"{TOKEN[:10]}\n{TOKEN[10:]}",
    "control": f"{TOKEN[:10]}\x01{TOKEN[10:]}",
    "non-ascii": f"{TOKEN[:10]}é{TOKEN[10:]}",
}


@pytest.mark.parametrize("value", list(_BAD.values()), ids=list(_BAD))
def test_a_token_that_cannot_be_a_header_value_stops_before_anything_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    monkeypatch.setenv(GITHUB_TOKEN_ENV, value)
    seen: list[object] = []
    monkeypatch.setattr(_download, "urlopen", _raising(AssertionError("a request was sent"), seen))

    assert _pin_ripgrep(tmp_path) == 1

    captured = capsys.readouterr()
    assert seen == []
    assert f"ERROR: E_SETUP_CONFIG_INVALID: {GITHUB_TOKEN_ENV} holds a character other than printable ASCII" in captured.err
    for shown in (captured.out, captured.err):
        assert TOKEN[:10] not in shown
        assert TOKEN[10:] not in shown
    assert "Traceback" not in captured.err
    assert not (tmp_path / "setup-tools.lock.yaml").exists()
