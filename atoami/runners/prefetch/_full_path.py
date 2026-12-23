# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Which of the files a Prefetch file loaded is the executable it is named after (design 10「パスのハッシュによる確認」)."""

from __future__ import annotations

from pathlib import PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

#: From this many candidates on the name alone cannot decide, and they are all kept.
_PATH_MATCH_AMBIGUOUS_THRESHOLD = 2

#: The format version of Windows XP and Server 2003, the only one whose hash differs.
_XP_FORMAT_VERSION = 17


def _is_executable_extension(filename: str) -> bool:
    """Return True if the filename has an executable extension."""
    return PureWindowsPath(filename).suffix.lower() in {".exe", ".scr", ".com"}


#: Windows 10+ records ``\VOLUME{...}`` device names; the hash Windows used was over
#: ``\DEVICE\HARDDISKVOLUME<n>`` with ``n`` from 1 to 255, and the number is not kept
#: (docs/design/10-normalized-schema.md「パスのハッシュによる確認」, ADR-0113).
_VOLUME_PREFIX = "\\VOLUME{"
_DEVICE_PREFIX = "\\DEVICE\\HARDDISKVOLUME"
_MAX_VOLUME_NUMBER = 255

#: The 32-bit accumulator above this value reads as negative, and the XP hash negates it.
_XP_NEGATION_THRESHOLD = 0x80000000

#: The path is hashed as it was recorded, with only ASCII ``a``-``z`` folded to ``A``-``Z``.
#: Windows already upper-cased what it wrote (none of the reference image's 47,136
#: recorded paths has a lower-case letter outside the volume GUID), so no case table is
#: consulted -- not Python's, whose Unicode version moves with the runtime, and not
#: .NET's, which the review found disagrees for characters such as ``U+0264``. A stray
#: lower-case non-ASCII letter left in a record only makes the hash not match
#: (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
_ASCII_LOWER_TO_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _hashed_utf16(path: str) -> bytes:
    """The path as it reaches the hash: its recorded characters in UTF-16LE, ASCII letters upper-cased."""
    return path.translate(_ASCII_LOWER_TO_UPPER).encode("utf-16-le")


def _prefetch_path_hash(path: str, *, format_version: int) -> int:
    """The hash Windows puts in the file name and header of a version-``format_version`` prefetch.

    Windows hashes the executable's upper-case NT device path, the bytes of its UTF-16LE
    encoding (low byte then high byte) folded into one 32-bit unsigned value that wraps
    around on overflow. Version 17 folds the result into ``mod 1000000007``; versions 23
    and later keep the accumulator as it is
    (docs/design/10-normalized-schema.md「パスのハッシュによる確認」).
    """
    accumulator = 0 if format_version == _XP_FORMAT_VERSION else 314159
    for byte in _hashed_utf16(path):
        accumulator = (accumulator * 37 + byte) & 0xFFFFFFFF
    if format_version == _XP_FORMAT_VERSION:
        accumulator = (accumulator * 314159269) & 0xFFFFFFFF
        if accumulator > _XP_NEGATION_THRESHOLD:
            accumulator = (0 - accumulator) & 0xFFFFFFFF
        return accumulator % 1000000007
    return accumulator


def _candidate_hash_paths(path: str) -> Iterator[str]:
    r"""Yield every path Windows could have hashed for ``path``.

    The path itself (versions before 10 recorded the device path), and for a
    ``\VOLUME{...}`` path also the same path under every ``\DEVICE\HARDDISKVOLUME<n>``
    with ``n`` from 1 to 255, since the number the hash was made over is not recorded.
    """
    yield path
    if not path.upper().startswith(_VOLUME_PREFIX):
        return
    name_end = path.find("}")
    if name_end < 0 or name_end + 1 >= len(path):
        return
    rest = path[name_end + 1 :]
    for number in range(1, _MAX_VOLUME_NUMBER + 1):
        yield f"{_DEVICE_PREFIX}{number}{rest}"


def _hashes_candidate(candidate: str, *, pf_hash: int, format_version: int) -> bool:
    """Whether the recorded ``pf_hash`` is the hash of any path Windows could have used."""
    return any(_prefetch_path_hash(path, format_version=format_version) == pf_hash for path in _candidate_hash_paths(candidate))


def _find_prefetch_matches(  # noqa: C901
    *,
    executable_name: str,
    files_loaded: list[str],
    pf_hash: int | None,
    format_version: int,
) -> tuple[str | None, bool | None, list[str]]:
    """Return (detected_full_path_or_none, full_path_validated_or_none, path_match_candidates).

    Candidate selection -- the executable extensions, the name equality, the prefix for a
    name cut at the 30-character limit -- is unchanged; the hash then decides among the
    candidates (docs/design/10-normalized-schema.md「パスのハッシュによる確認」). The third
    element lists every candidate only when there are two or more, so callers keep storing
    it under the same rule as before; a missing ``pf_hash`` matches nothing.
    """
    target_name = executable_name.strip().lower()
    if not target_name:
        return (None, None, [])

    # FilesLoaded holds Windows paths whatever the analysis host is: a POSIX Path would
    # not split them at the backslashes and would compare the whole path as the name.
    exact_matches = []
    for loaded in files_loaded:
        candidate = PureWindowsPath(loaded).name.lower()
        if candidate == target_name and loaded not in exact_matches:
            exact_matches.append(loaded)

    candidates = exact_matches
    if not candidates:
        prefix_matches = []
        for loaded in files_loaded:
            candidate = PureWindowsPath(loaded).name.lower()
            if not _is_executable_extension(loaded):
                continue
            if candidate.startswith(target_name) and loaded not in prefix_matches:
                prefix_matches.append(loaded)
        candidates = prefix_matches

    if not candidates:
        return (None, None, [])

    if pf_hash is None:
        matches = []
    else:
        matches = [candidate for candidate in candidates if _hashes_candidate(candidate, pf_hash=pf_hash, format_version=format_version)]

    if len(candidates) == 1:
        return (candidates[0], bool(matches), [])
    if len(matches) == 1:
        return (matches[0], True, sorted(candidates))
    return (None, None, sorted(candidates))
