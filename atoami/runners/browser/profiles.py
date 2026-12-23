# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Finding the browser profiles in a ``browser_dir`` and naming their browser (docs/design/10-normalized-schema.md 10.11「プロファイルとブラウザ」)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

#: The browser of a root directory, by its path below the user's home (case-insensitive). The same places the extraction
#: profile's ``per_user_trees`` copies (docs/design/15-disk-image-extraction.md 15.4).
BROWSER_ROOTS: dict[str, tuple[str, ...]] = {
    "chrome": ("AppData/Local/Google/Chrome/User Data", ".config/google-chrome", ".var/app/com.Google.Chrome/config/google-chrome"),
    "chromium": (
        "AppData/Local/Chromium/User Data",
        ".config/chromium",
        "snap/chromium/common/chromium",
        ".var/app/org.chromium.Chromium/config/chromium",
    ),
    "edge": ("AppData/Local/Microsoft/Edge/User Data", ".config/microsoft-edge", ".var/app/com.microsoft.Edge/config/microsoft-edge"),
    "brave": (
        "AppData/Local/BraveSoftware/Brave-Browser/User Data",
        ".config/BraveSoftware/Brave-Browser",
        ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",
    ),
    "vivaldi": ("AppData/Local/Vivaldi/User Data", ".config/vivaldi"),
    "opera": ("AppData/Roaming/Opera Software/Opera Stable", ".config/opera"),
    "opera_gx": ("AppData/Roaming/Opera Software/Opera GX Stable",),
    "firefox": (
        "AppData/Roaming/Mozilla/Firefox",
        ".mozilla/firefox",
        "snap/firefox/common/.mozilla/firefox",
        ".var/app/org.mozilla.firefox/.mozilla/firefox",
        # The local profiles, which hold ``cache2`` (docs/design/10-normalized-schema.md 10.11「Firefoxのキャッシュ」).
        "AppData/Local/Mozilla/Firefox",
        ".cache/mozilla/firefox",
        "snap/firefox/common/.cache/mozilla/firefox",
        ".var/app/org.mozilla.firefox/cache/mozilla/firefox",
    ),
}
_BROWSER_BY_ROOT = {path.lower(): browser for browser, paths in BROWSER_ROOTS.items() for path in paths}

#: The places a Chromium browser keeps its HTTP cache and ``Code Cache`` outside the profile, by browser (docs/design/10-normalized-schema.md
#: 10.11「Chromiumのローカルの場所」, ADR-0146). A directory holding ``Cache`` or ``Code Cache`` below one of them is a local profile.
CHROMIUM_LOCAL_ROOTS: dict[str, tuple[str, ...]] = {
    "chrome": (".cache/google-chrome", ".var/app/com.google.Chrome/cache/google-chrome"),
    "chromium": (".cache/chromium", "snap/chromium/common/.cache/chromium", ".var/app/org.chromium.Chromium/cache/chromium"),
    "edge": (".cache/microsoft-edge", ".var/app/com.microsoft.Edge/cache/microsoft-edge"),
    "brave": (".cache/BraveSoftware/Brave-Browser", ".var/app/com.brave.Browser/cache/BraveSoftware/Brave-Browser"),
    "vivaldi": (".cache/vivaldi",),
    "opera": ("AppData/Local/Opera Software/Opera Stable", ".cache/opera"),
    "opera_gx": ("AppData/Local/Opera Software/Opera GX Stable",),
}
_BROWSER_BY_LOCAL_ROOT = {path.lower(): browser for browser, paths in CHROMIUM_LOCAL_ROOTS.items() for path in paths}
#: A directory holding one of these, below a local location, is a Chromium local profile.
CHROMIUM_CACHE_DIRECTORIES = ("Cache", "Code Cache")
#: The only capabilities that read a Chromium local profile: the other stores stay in the profile itself (ADR-0146).
CHROMIUM_LOCAL_CAPABILITIES = frozenset({"chromium_cache", "chromium_code_cache"})

#: Internet Explorer's files, below the user's directory (10.11「Internet ExplorerのWebCacheとindex.dat」). ``index.dat`` is found anywhere
#: below it; ``WebCacheV*.dat`` only in the ``WebCache`` directory, matched in lower case.
IE_INDEX_DAT = "index.dat"
IE_WEBCACHE_DIRECTORY = ("appdata", "local", "microsoft", "windows", "webcache")
IE_WEBCACHE_PREFIX = "webcachev"
IE_WEBCACHE_SUFFIX = ".dat"

CHROMIUM_PROFILE_MARKERS = ("Preferences",)
FIREFOX_PROFILE_MARKERS = ("prefs.js", "places.sqlite")
#: A directory holding this one is a Firefox profile too: the local profile, which has the cache and none of the roaming files.
FIREFOX_CACHE_DIRECTORY = "cache2"
LOCAL_STATE = "Local State"
PROFILES_INI = "profiles.ini"
FIREFOX_PROFILES_DIRECTORY = "profiles"


@dataclass(frozen=True, slots=True)
class Profile:
    """One browser profile: its directory, the browser root it belongs to and the browser's name."""

    engine: str
    directory: Path
    root: Path
    #: None when the root sits at a place the table of browsers does not list.
    browser: str | None
    #: The profile's path below ``root``, ``/`` separated; ``None`` for Internet Explorer, which has no profiles.
    name: str | None
    #: A Chromium directory that only holds the cache, which lies outside its profile (ADR-0146).
    local: bool = False


def _relative(path: Path, base: Path) -> str:
    """``path`` below ``base`` with ``/``; a profile that is its own root is named by its directory."""
    return PurePosixPath(*path.relative_to(base).parts).as_posix() if path != base else path.name


def browser_name(root: Path, artifact_path: Path) -> str | None:
    """The browser of ``root``: its path below the user's directory (``<username>/``) looked up in :data:`BROWSER_ROOTS`."""
    parts = root.relative_to(artifact_path).parts
    if len(parts) < 2:  # noqa: PLR2004 -- a user directory and something below it
        return None
    return _BROWSER_BY_ROOT.get(PurePosixPath(*parts[1:]).as_posix().lower())


def _below_user(path: Path, artifact_path: Path) -> str | None:
    """``path`` below the user's directory (``<username>/``) in lower case with ``/``; None when it is not below one."""
    parts = path.relative_to(artifact_path).parts
    return PurePosixPath(*parts[1:]).as_posix().lower() if len(parts) >= 2 else None  # noqa: PLR2004 -- a user directory and something below it


def _ancestors(directory: Path, artifact_path: Path) -> list[Path]:
    """The directories above ``directory`` up to and including the artifact root, nearest first."""
    found: list[Path] = []
    current = directory.parent
    while True:
        found.append(current)
        if current in {artifact_path, current.parent}:
            return found
        current = current.parent


def _chromium_root(directory: Path, artifact_path: Path) -> Path:
    """The nearest of the profile directory and its ancestors that holds ``Local State``; the profile's parent when none does.

    The profile itself is the root for Opera, whose one directory holds both ``Preferences`` and ``Local State``.
    """
    if directory == artifact_path:
        return directory
    return next((path for path in [directory, *_ancestors(directory, artifact_path)] if (path / LOCAL_STATE).is_file()), directory.parent)


def _chromium_local_profile(directory: Path, artifact_path: Path) -> Profile | None:
    """The local profile of ``directory`` (which holds ``Cache`` or ``Code Cache``): the profile is named by its path below the local
    location it lies in, or by its own name when it is the location; None when it lies in none (ADR-0146)."""
    if directory == artifact_path:
        # The artifact root is above every user directory, so it lies in no location, and its ancestors are outside the artifact.
        return None
    for path in (directory, *_ancestors(directory, artifact_path)):
        below = _below_user(path, artifact_path)
        browser = _BROWSER_BY_LOCAL_ROOT.get(below) if below is not None else None
        if browser is not None:
            return Profile("chromium", directory, path, browser, _relative(directory, path), local=True)
    return None


def _firefox_root(directory: Path, artifact_path: Path) -> Path:
    if directory == artifact_path:
        return directory
    for path in _ancestors(directory, artifact_path):
        if (path / PROFILES_INI).is_file():
            return path
    parent = directory.parent
    # Windows keeps the profiles under ``Profiles`` beside ``profiles.ini``'s directory.
    return parent.parent if parent.name.lower() == FIREFOX_PROFILES_DIRECTORY and parent != artifact_path else parent


def _holds_ie_files(parts: tuple[str, ...], names: set[str]) -> bool:
    """Whether a directory (``parts`` below the user's directory) holds an ``index.dat`` or, in the ``WebCache`` directory, a ``WebCacheV*.dat``."""
    if IE_INDEX_DAT in names:
        return True
    in_webcache = tuple(part.lower() for part in parts) == IE_WEBCACHE_DIRECTORY
    return in_webcache and any(name.lower().startswith(IE_WEBCACHE_PREFIX) and name.lower().endswith(IE_WEBCACHE_SUFFIX) for name in names)


def find_profiles(artifact_path: Path) -> list[Profile]:
    """Every Chromium and Firefox profile below ``artifact_path`` in path order (a directory that is both counts for both).

    Internet Explorer has no profile: each user's directory (the first level) that holds one of its files counts once, as an ``ie`` profile
    (named by the directory, with no ``browser``; the readers name the browser of the rows themselves).

    A directory that only holds ``cache2`` is the local profile of a Firefox when it lies in one of the places the table of browsers
    lists for Firefox; anywhere else a directory called ``cache2`` is just a directory. The same holds for a directory that only
    holds ``Cache`` or ``Code Cache`` and one of the Chromium local locations (:data:`CHROMIUM_LOCAL_ROOTS`).
    """
    profiles: list[Profile] = []
    ie_users: set[str] = set()
    for current, directories, files in os.walk(artifact_path):
        directories.sort()
        names = set(files)
        directory = type(artifact_path)(current)
        below = directory.relative_to(artifact_path).parts
        if below and below[0] not in ie_users and _holds_ie_files(below[1:], names):
            ie_users.add(below[0])
            profiles.append(Profile("ie", artifact_path / below[0], artifact_path / below[0], None, None))
        if names.intersection(CHROMIUM_PROFILE_MARKERS):
            root = _chromium_root(directory, artifact_path)
            profiles.append(Profile("chromium", directory, root, browser_name(root, artifact_path), _relative(directory, root)))
        elif cache_names := [name for name in CHROMIUM_CACHE_DIRECTORIES if name in directories]:
            local = _chromium_local_profile(directory, artifact_path)
            if local is not None:
                profiles.append(local)
                for name in cache_names:
                    directories.remove(name)  # thousands of files no profile is found in
        if names.intersection(FIREFOX_PROFILE_MARKERS):
            root = _firefox_root(directory, artifact_path)
            profiles.append(Profile("firefox", directory, root, browser_name(root, artifact_path), _relative(directory, root)))
        elif FIREFOX_CACHE_DIRECTORY in directories:
            root = _firefox_root(directory, artifact_path)
            if browser_name(root, artifact_path) == "firefox":
                profiles.append(Profile("firefox", directory, root, "firefox", _relative(directory, root)))
                directories.remove(FIREFOX_CACHE_DIRECTORY)  # thousands of files no profile is found in
    return profiles
