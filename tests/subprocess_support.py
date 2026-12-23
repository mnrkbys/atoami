# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Replacing a function of ``subprocess`` for one module of the product, not for the whole process."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from types import ModuleType

    import pytest


def patch_subprocess(monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str, replacement: Any) -> None:  # noqa: ANN401 -- a fake of any shape
    """Make ``module``'s own ``subprocess`` reference a stand-in whose ``name`` is ``replacement`` and whose other names are as they were.

    ``monkeypatch.setattr(module.subprocess, name, ...)`` replaces it for every user of ``subprocess``, such as a library that runs
    ``ldconfig`` on first use. The real ``run`` taken from a stand-in with a fake ``Popen`` still starts its process with the real ``Popen``.
    """
    monkeypatch.setattr(module, "subprocess", SimpleNamespace(**{**vars(module.subprocess), name: replacement}))
