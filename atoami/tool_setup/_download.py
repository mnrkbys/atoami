# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Downloading and unpacking the artifacts a setup handler installs.

Kept on ``urllib.request`` deliberately: setup-tools is the only network client in
the project and its needs (one GET, one file) do not justify a runtime dependency.

Every fetch ends in ``E_SETUP_DOWNLOAD_FAILED`` when the network does (an HTTP error, a failed
connection, a timeout), and the optional GitHub token is sent to ``api.github.com`` and nowhere
else (docs/design/11-entrypoints.md「`setup-tools`仕様」, ADR-0111).
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import tarfile
import zipfile
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

_USER_AGENT = "atoami-setup"
_METADATA_TIMEOUT_SECONDS = 60
_DOWNLOAD_TIMEOUT_SECONDS = 120

#: The only variable a token is read from. ``GITHUB_TOKEN`` and ``GH_TOKEN`` often hold a token that can write, for other tools.
GITHUB_TOKEN_ENV = "ATOAMI_GITHUB_TOKEN"  # noqa: S105 -- the name of the variable, not a secret
_GITHUB_API_HOST = "api.github.com"
#: What a token may be made of once its surrounding whitespace is gone: printable ASCII, no space.
_TOKEN_CHARACTERS = re.compile(r"[\x21-\x7e]+")

#: What a fetch can fail with. Only the request and the read of its response happen inside the boundary that converts it,
#: never the writing of the result, so an ``OSError`` here is the network's (a refused or reset connection, a timeout, a failed
#: TLS read) and not the file system's.
_NETWORK_ERRORS = (OSError, http.client.HTTPException)


def _github_token() -> str | None:
    """The token from the environment, or ``None`` when it is not set or empty.

    Whitespace around the value is removed (a copy brings it along). Anything that is not printable ASCII is refused here,
    before a request is built, because the HTTP library's own error for such a header quotes the value
    (``E_SETUP_CONFIG_INVALID`` names the variable alone).
    """
    token = os.environ.get(GITHUB_TOKEN_ENV, "").strip()
    if not token:
        return None
    if _TOKEN_CHARACTERS.fullmatch(token) is None:
        msg = (
            f"E_SETUP_CONFIG_INVALID: {GITHUB_TOKEN_ENV} holds a character other than printable ASCII "
            "(a space, a control character or a non-ASCII character inside the value); it is not shown here"
        )
        raise ValueError(msg)
    return token


def _is_github_api(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme == "https" and parts.netloc == _GITHUB_API_HOST


def _request(url: str, *, authenticated: bool, accept: str | None = None) -> Request:
    """The GET for ``url``; ``authenticated`` is the caller's own decision to send the token, which is made only for release metadata.

    A caller that does not ask never sends it, whatever the URL: an artifact download or the .NET metadata stays anonymous even
    when it happens to be served from ``api.github.com`` (ADR-0111).
    """
    request = Request(url, headers={"User-Agent": _USER_AGENT})  # noqa: S310 -- release URLs come from the setup config, not user input
    if accept is not None:
        request.add_header("Accept", accept)
    if authenticated and _is_github_api(url) and (token := _github_token()) is not None:
        # Not ``add_header``: ``urllib``'s redirect handler copies those headers to wherever a redirect leads, another host
        # included. An unredirected header goes with this request alone (ADR-0111).
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return request


class _NotFoundError(RuntimeError):
    """``E_SETUP_DOWNLOAD_FAILED`` for a URL that answers HTTP 404."""


def _failed(url: str, detail: str) -> RuntimeError:
    return RuntimeError(f"E_SETUP_DOWNLOAD_FAILED: {url}: {detail}")


def _http_failure(url: str, error: HTTPError, *, sent_token: bool) -> RuntimeError:
    """The ``E_SETUP_DOWNLOAD_FAILED`` for an HTTP error response, with what GitHub's API says to do about a limit or a token."""
    detail = f"HTTP {error.code} {error.reason}"
    if _is_github_api(url):
        if error.code in {HTTPStatus.FORBIDDEN, HTTPStatus.TOO_MANY_REQUESTS} and error.headers.get("X-RateLimit-Remaining") == "0":
            detail += _rate_limit_advice(error.headers.get("X-RateLimit-Reset"), sent_token=sent_token)
        elif error.code == HTTPStatus.UNAUTHORIZED and sent_token:
            detail += f"; GitHub did not accept the token in {GITHUB_TOKEN_ENV}"
    failure = _failed(url, detail)
    return _NotFoundError(str(failure)) if error.code == HTTPStatus.NOT_FOUND else failure


def _rate_limit_advice(reset: str | None, *, sent_token: bool) -> str:
    try:
        until = f" until {datetime.fromtimestamp(int(str(reset)), UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}"
    except (TypeError, ValueError, OverflowError, OSError):
        until = ""
    if sent_token:
        return f"; the GitHub API rate limit of the token in {GITHUB_TOKEN_ENV} is used up{until}"
    return (
        f"; the GitHub API rate limit is used up{until}. Set {GITHUB_TOKEN_ENV} to a read-only GitHub token "
        "(fine-grained, public repositories, no permissions) to raise it from 60 to 5,000 requests per hour"
    )


def _fetch_bytes(url: str, *, timeout: float, authenticated: bool = False, accept: str | None = None) -> bytes:
    """Fetch ``url`` and return its body; a failure of the network is ``E_SETUP_DOWNLOAD_FAILED`` naming the URL.

    Only what the network does is converted: writing the result is the caller's, so a full disk there stays a full disk.
    The original exception is not chained, so nothing the HTTP library puts in it can reach the message that is shown.
    """
    request = _request(url, authenticated=authenticated, accept=accept)
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 -- see _request
            return response.read()
    except HTTPError as exc:
        raise _http_failure(url, exc, sent_token=request.has_header("Authorization")) from None
    except _NETWORK_ERRORS as exc:
        reason = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
        raise _failed(url, str(reason)) from None


def fetch_text(url: str) -> str:
    """The text served at ``url`` (a checksum list), decoded as UTF-8."""
    return _fetch_bytes(url, timeout=_METADATA_TIMEOUT_SECONDS).decode("utf-8", errors="replace")


def fetch_json_value(url: str) -> object:
    """The JSON value served at ``url`` (an array or an object); not JSON is ``E_SETUP_DOWNLOAD_FAILED``."""
    try:
        return json.loads(_fetch_bytes(url, timeout=_METADATA_TIMEOUT_SECONDS))
    except ValueError:
        raise _failed(url, "the response is not JSON") from None


def download_file(url: str, target_path: Path) -> None:
    """Fetch ``url`` and write it to ``target_path``."""
    target_path.write_bytes(_fetch_bytes(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS))


def download_pinned(url: str, target_path: Path, *, tool: str) -> None:
    """:func:`download_file` for a URL the lock pins: a 404 also says what to do, as upstream can replace or remove a release."""
    try:
        download_file(url, target_path)
    except _NotFoundError as exc:
        msg = (
            f"{exc}. The file the lock pins is no longer served; upstream may have replaced or removed the release. "
            "Update AtoAmi and run this command again. If no update fixes it, "
            f"`atoami setup-tools pin --tool {tool}` pins the latest release, which AtoAmi may not have been tested with; "
            "then install again. If this command was given --setup-lock or --setup-config, give the same ones to both. "
            "`pin` rewrites that lock file (config/setup-tools.lock.yaml unless --setup-lock names another), "
            "so restore it before updating AtoAmi later."
        )
        raise RuntimeError(msg) from None


def sha256_of_file(path: Path) -> str:
    """The SHA-256 of ``path`` as lowercase hex."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha512_of_file(path: Path) -> str:
    """The SHA-512 of ``path`` as lowercase hex (Microsoft publishes its runtime digests in SHA-512)."""
    digest = hashlib.sha512()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def digest_mismatch_message(*, tool: str, url: str, expected: str, actual: str, expected_from: str) -> str:
    """The ``E_SETUP_DIGEST_MISMATCH`` text; ``expected_from`` names where the expected value came from.

    The algorithm is read off the digest's length: 64 hex digits are SHA-256, 128 are SHA-512.
    """
    algorithm = "SHA-512" if len(actual) == len(hashlib.sha512(b"").hexdigest()) else "SHA-256"
    return (
        f"E_SETUP_DIGEST_MISMATCH: {tool}: {url} has {algorithm} {actual}, but {expected_from} says {expected}. "
        f"If upstream replaced the file on purpose, run `atoami setup-tools pin --tool {tool}` "
        "and review the change to the lock before committing it."
    )


def download_verified(url: str, target_path: Path, *, expected_sha256: str, tool: str) -> None:
    """Fetch ``url`` to ``target_path`` and check it against the lock's SHA-256.

    The caller unpacks or runs ``target_path`` itself, never a second fetch: what was
    checked is what is used (docs/design/11-entrypoints.md「`setup-tools`仕様」).
    """
    download_pinned(url, target_path, tool=tool)
    actual = sha256_of_file(target_path)
    if actual != expected_sha256:
        raise RuntimeError(
            digest_mismatch_message(tool=tool, url=url, expected=expected_sha256, actual=actual, expected_from="setup-tools.lock.yaml"),
        )


def escaping_member_names(names: Iterable[str]) -> list[str]:
    """The archive member names that are absolute or climb out with ``..``: nothing is unpacked from an archive that has one."""
    return [name for name in names if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts]


def extract_zip_checked(archive_path: Path, target_dir: Path) -> None:
    """Unpack a zip archive into ``target_dir``, refusing it whole when a member would land outside it.

    ``E_SETUP_INSTALL_FAILED`` rather than the quiet rewriting ``ZipFile.extractall`` does, which would
    unpack a member under a name the archive did not give it.
    """
    try:
        with zipfile.ZipFile(archive_path) as archive:
            escaping = escaping_member_names(info.filename for info in archive.infolist())
            if not escaping:
                target_dir.mkdir(parents=True, exist_ok=True)
                archive.extractall(target_dir)  # noqa: S202 -- zipfile, not tarfile; the members were checked above
    except (zipfile.BadZipFile, OSError) as exc:
        msg = f"E_SETUP_INSTALL_FAILED: {archive_path.name} could not be unpacked safely: {exc}"
        raise RuntimeError(msg) from exc
    if escaping:
        msg = f"E_SETUP_INSTALL_FAILED: {archive_path.name} could not be unpacked safely: absolute or parent-relative member(s) {escaping}"
        raise RuntimeError(msg)


def extract_tar_checked(archive_path: Path, target_dir: Path) -> None:
    """Unpack a tar archive into ``target_dir``, refusing it whole when a member would land outside it.

    An absolute name is refused outright, as the ``data`` filter below would only strip its
    leading slash and unpack it quietly under the wrong name; the filter itself refuses links
    and special files that point outside the destination.
    """
    try:
        with tarfile.open(archive_path) as archive:
            escaping = escaping_member_names(member.name for member in archive.getmembers())
            if not escaping:
                target_dir.mkdir(parents=True, exist_ok=True)
                archive.extractall(target_dir, filter="data")
    except (tarfile.TarError, OSError) as exc:
        msg = f"E_SETUP_INSTALL_FAILED: {archive_path.name} could not be unpacked safely: {exc}"
        raise RuntimeError(msg) from exc
    if escaping:
        msg = f"E_SETUP_INSTALL_FAILED: {archive_path.name} could not be unpacked safely: absolute or parent-relative member(s) {escaping}"
        raise RuntimeError(msg)


def extract_zip(archive_path: Path, target_dir: Path) -> None:
    """Unpack a zip archive into ``target_dir``."""
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        # ZipFile.extractall strips absolute and parent-relative components itself.
        archive.extractall(target_dir)  # noqa: S202 -- zipfile, not tarfile


def github_latest_release_api_url(release_url: str, *, tool_key: str) -> str:
    """Translate a GitHub releases page URL into its "latest release" API URL."""
    marker = "github.com/"
    if marker not in release_url or "/releases" not in release_url:
        msg = f"E_SETUP_CONFIG_INVALID: {tool_key}.release_url must point to GitHub releases"
        raise ValueError(msg)
    repo_part = release_url.split(marker, maxsplit=1)[1].split("/releases", maxsplit=1)[0].strip("/")
    return f"https://api.github.com/repos/{repo_part}/releases/latest"


def _fetch_json_object(url: str, *, authenticated: bool = False) -> dict[str, object]:
    """Return the JSON object served at ``url``.

    A body that is not UTF-8 or not JSON, or that is JSON but not an object, fails like any other fetch:
    ``E_SETUP_DOWNLOAD_FAILED`` naming the URL alone. The body is unknown content (an error page, a proxy's
    HTML), so it is never quoted into the message (docs/design/11-entrypoints.md「`setup-tools`仕様」).
    """
    body = _fetch_bytes(url, timeout=_METADATA_TIMEOUT_SECONDS, authenticated=authenticated)
    try:
        parsed = json.loads(body)
    except ValueError as exc:  # JSONDecodeError, which covers a body that is not even UTF-8; a token's E_SETUP_CONFIG_INVALID stays out of here
        raise _failed(url, "did not serve valid JSON") from exc
    if not isinstance(parsed, dict):
        raise _failed(url, "did not serve valid JSON")
    return parsed


def fetch_latest_github_release(release_url: str, *, tool_key: str) -> dict[str, object]:
    """Return the GitHub "latest release" metadata for a releases page URL."""
    api_url = github_latest_release_api_url(release_url, tool_key=tool_key)
    # The one request that carries the token: the release metadata ``pin`` reads, and YARA Forge's placement (ADR-0111, ADR-0225).
    return _fetch_json_object(api_url, authenticated=True)


def release_assets(release: dict[str, object]) -> list[dict[str, object]]:
    """Return the release's asset objects, rejecting a malformed payload."""
    assets = release.get("assets")
    if not isinstance(assets, list):
        msg = "E_SETUP_DOWNLOAD_FAILED: release assets are missing"
        raise TypeError(msg)
    return [asset for asset in assets if isinstance(asset, dict) and isinstance(asset.get("name"), str)]


def release_version(release: dict[str, object]) -> str:
    """Return the release version without its leading ``v``."""
    return str(release.get("tag_name") or release.get("name") or "latest").lstrip("v")


def fetch_document_accepting(url: str, accept: str) -> dict[str, object]:
    """The JSON object served at ``url`` to a client that asks for ``accept`` (the package index's JSON form)."""
    body = _fetch_bytes(url, timeout=_METADATA_TIMEOUT_SECONDS, accept=accept)
    try:
        parsed = json.loads(body)
    except ValueError:
        raise _failed(url, "did not serve valid JSON") from None
    if not isinstance(parsed, dict):
        raise _failed(url, "did not serve valid JSON")
    return parsed


def fetch_bytes_verified(url: str, *, expected_sha256: str, tool: str) -> bytes:
    """The body at ``url``, which must have ``expected_sha256`` (``E_SETUP_DIGEST_MISMATCH`` otherwise)."""
    body = _fetch_bytes(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS)
    actual = hashlib.sha256(body).hexdigest()
    if actual != expected_sha256:
        raise RuntimeError(
            digest_mismatch_message(tool=tool, url=url, expected=expected_sha256, actual=actual, expected_from="the package index"),
        )
    return body


def fetch_json_document(url: str) -> dict[str, object]:
    """Return the JSON object served at ``url`` (the .NET release metadata)."""
    return _fetch_json_object(url)
