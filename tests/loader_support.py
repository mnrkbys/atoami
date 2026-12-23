# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A stand-in for the dynamic loader as ``setup-tools``' OS-package check meets it (ADR-0210)."""

from __future__ import annotations


class FakeLoader:
    """Which SONAMEs ``library_loadable`` asked the loader for, and which of them the host lacks."""

    def __init__(self) -> None:
        self.loaded: list[str] = []
        self.missing: set[str] = set()

    def __call__(self, name: str) -> None:
        self.loaded.append(name)
        if name in self.missing:
            msg = f"{name}: cannot open shared object file: No such file or directory"
            raise OSError(msg)
