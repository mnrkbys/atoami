# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>

"""The file that took a pinned one's place under the same version (ADR-0285; design ch.11「差し替えられた配布物」).

MemProcFS names its release files after the version and a date, and upstream replaces them under the same tag.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from atoami.tool_setup import _download
from atoami.tool_setup.resolve import MEMPROCFS_ARCHIVES

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.lock import LockedArtifact

_PINNED_URL: Final = re.compile(
    r"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/releases/download/(?P<tag>[\w.-]+)/"
    r"(?P<stem>[\w.-]+-)(?P<date>\d{8})(?P<suffix>\.zip|\.tar\.gz)"
)
_DIGEST: Final = re.compile(r"sha256:([0-9a-f]{64})")


def download_pinned_or_replaced(artifact: LockedArtifact, key: str, target: Path, *, tool: str) -> tuple[str, str] | None:
    """Fetch ``artifact``; when its URL answers 404, the one re-dated file of its release tag instead.

    Returns the URL and SHA-256 of the file used in its place, or None when the pinned one was fetched. With no file to
    use, the pinned URL's own error is raised.
    """
    assert artifact.sha256 is not None  # noqa: S101 -- the lock validation requires a sha256 for this tool
    try:
        _download.download_verified(artifact.url, target, expected_sha256=artifact.sha256, tool=tool)
    except RuntimeError as exc:
        # The downloader adds its advice to a new error; the 404 it answers stays as the context.
        pinned = _pinned_release_file(artifact, key)
        if pinned is None or not isinstance(exc.__context__, _download._NotFoundError):  # noqa: SLF001
            raise
        gone = exc
    else:
        return None

    try:
        found = _find_replacement(pinned)
        if found is None:
            raise gone
        url, expected = found
        _download.download_file(url, target)
    except (RuntimeError, TypeError, ValueError) as exc:  # TypeError: a release answer without its assets
        if exc is gone or not str(exc).startswith("E_SETUP_DOWNLOAD_FAILED: "):
            raise
        msg = f"{gone} Looking for a file that replaced it failed: {str(exc).removeprefix('E_SETUP_DOWNLOAD_FAILED: ')}"
        raise RuntimeError(msg) from exc
    actual = _download.sha256_of_file(target)
    if actual != expected:
        raise RuntimeError(
            _download.digest_mismatch_message(tool=tool, url=url, expected=expected, actual=actual, expected_from="GitHub's digest for it")
        )
    return url, expected


def _pinned_release_file(artifact: LockedArtifact, key: str) -> re.Match[str] | None:
    """The parts of a pinned URL whose file name is MemProcFS's for the lock's version and key, or None."""
    pinned = _PINNED_URL.fullmatch(artifact.url)
    if pinned is None:
        return None
    named = MEMPROCFS_ARCHIVES[key].fullmatch(artifact.url.rsplit("/", 1)[-1])
    return pinned if named is not None and named["version"] == artifact.version else None


def _find_replacement(pinned: re.Match[str]) -> tuple[str, str] | None:
    """The URL and digest of the only later-dated file with the pinned name in the same release, if it has a digest."""
    repo, tag = pinned["repo"], pinned["tag"]
    release = _download._fetch_json_object(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", authenticated=True)  # noqa: SLF001
    name_pattern = re.compile(re.escape(pinned["stem"]) + r"(\d{8})" + re.escape(pinned["suffix"]))
    candidates = [
        asset
        for asset in _download.release_assets(release)
        if (match := name_pattern.fullmatch(str(asset.get("name")))) is not None and match[1] > pinned["date"]
    ]
    if len(candidates) != 1:
        return None
    url = f"https://github.com/{repo}/releases/download/{tag}/{candidates[0]['name']}"
    digest = _DIGEST.fullmatch(str(candidates[0].get("digest")))
    if digest is None or candidates[0].get("browser_download_url") != url:
        return None
    return url, digest[1]
