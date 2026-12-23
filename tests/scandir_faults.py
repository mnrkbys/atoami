# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Make what a directory listing says of chosen entries wrong, the way a failing disk or a junction would.

The listings of ``core.integrity`` and the search ask the ``os.DirEntry`` they are handed, and that C type cannot be patched; a listing
that hands out stand-ins for chosen paths can. A method named in ``overrides`` is replaced by the callable given for it.
"""

from __future__ import annotations

import errno
import os
from typing import TYPE_CHECKING, Any, NoReturn, Self

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    import pytest


def raise_eio(*_args: object, **_kwargs: object) -> NoReturn:
    """An entry that cannot be examined: the disk answers with an I/O error."""
    raise OSError(errno.EIO, "Input/output error")


Overrides = dict[str, "Callable[..., Any]"]


class _Entry:
    def __init__(self, entry: os.DirEntry[str], overrides: Overrides) -> None:
        self._entry = entry
        self._overrides = overrides

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 -- whatever the entry has
        return self._overrides.get(name) or getattr(self._entry, name)


class _Listing:
    def __init__(self, listing: Any, faults: dict[str, Overrides]) -> None:  # noqa: ANN401 -- an ``os.scandir`` result
        self._listing = listing
        self._faults = faults

    def __enter__(self) -> Self:
        self._listing.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self._listing.__exit__(*exc)

    def __iter__(self) -> Iterator[Any]:
        for entry in self._listing:
            yield _Entry(entry, self._faults[entry.path]) if entry.path in self._faults else entry


def fault_entries(monkeypatch: pytest.MonkeyPatch, faults: dict[Path, Overrides]) -> None:
    """From now on a listing of a directory gives, for each path in ``faults``, an entry whose methods are replaced as given."""
    by_path = {os.fspath(path): overrides for path, overrides in faults.items()}
    real = os.scandir

    def scandir(path: Any = ".") -> _Listing:  # noqa: ANN401 -- os.scandir's own signature
        return _Listing(real(path), by_path)

    monkeypatch.setattr(os, "scandir", scandir)
