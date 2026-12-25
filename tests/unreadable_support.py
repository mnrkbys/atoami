# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Making a file or directory unreadable for a test, and giving it back.

By taking its permissions away where they bind. Where they do not (root, Windows) the reads the server makes are made to
fail instead: opening a file and listing a directory, which is what hashing, listing and searching evidence read. The
substitute lives in this process only, so it does not reach a worker process the code under test starts.
"""

from __future__ import annotations

import errno
import glob
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

REAL_OPEN = Path.open
REAL_LISTDIR = os.listdir
REAL_SCANDIR = os.scandir


def permissions_work() -> bool:
    return sys.platform != "win32" and os.geteuid() != 0


def _deny_by_permissions(path: Path) -> Callable[[], None]:
    mode = path.stat().st_mode
    path.chmod(0)
    return lambda: path.chmod(mode)


class _SubstituteDenial:
    """Fails the two reads the hash makes, a file's open and a directory's listing, for the paths it was told to deny."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.denied: set[str] = set()
        denied = self.denied

        def fail(path: object) -> None:
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

        def open_(path: Path, *args: object, **kwargs: object) -> object:
            if str(path) in denied:
                fail(path)
            return REAL_OPEN(path, *args, **kwargs)  # type: ignore[arg-type]

        def scandir(path: object = ".") -> object:
            if str(path) in denied:
                fail(path)
            return REAL_SCANDIR(path)  # type: ignore[arg-type]

        def listdir(path: object = ".") -> object:
            if str(path) in denied:
                fail(path)
            return REAL_LISTDIR(path)  # type: ignore[call-overload]

        monkeypatch.setattr(Path, "open", open_)
        # ``Path.iterdir`` lists with ``os.scandir``; other readers of a directory use ``os.listdir``.
        monkeypatch.setattr(os, "listdir", listdir)
        monkeypatch.setattr(os, "scandir", scandir)
        # Python 3.13's glob keeps the ``os.scandir`` it was imported with, so ``Path.glob`` and ``rglob`` need their own.
        if hasattr(glob, "_StringGlobber"):
            monkeypatch.setattr(glob._StringGlobber, "scandir", staticmethod(scandir))  # noqa: SLF001

    def __call__(self, path: Path) -> Callable[[], None]:
        self.denied.add(str(path))
        return lambda: self.denied.discard(str(path))


@pytest.fixture(params=["permissions", "substitute"])
def deny(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Path], Callable[[], None]]]:
    """Make a file or directory unreadable, and return the function that makes it readable again.

    By permissions where they bind; where they do not (root, Windows) by failing the reads, which is the variant
    that runs there. Whatever is still denied when the test ends is given back.
    """
    if request.param == "permissions" and not permissions_work():
        pytest.skip("permissions do not bind root or Windows; the substitute variant runs there")
    deny_path = _deny_by_permissions if request.param == "permissions" else _SubstituteDenial(monkeypatch)
    restores: list[Callable[[], None]] = []

    def _deny(path: Path) -> Callable[[], None]:
        restores.append(deny_path(path))
        return restores[-1]

    _deny.variant = request.param  # type: ignore[attr-defined] -- tests that cannot run under the substitute ask which one this is
    yield _deny

    # Last denied is given back first: a directory has to be listable again before its entries can be reached.
    for restore in reversed(restores):
        restore()
