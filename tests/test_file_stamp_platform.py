# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Where a verification can be reused at all (ADR-0249)."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from atoami.core import file_stamp

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_nothing_is_eligible_off_linux(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Windows reports the creation time as ctime, which does not move when content is rewritten and the modification time restored."""
    mounts = file_stamp._parse_mountinfo(["1 0 8:1 / / rw - ext4 /dev/a rw"])  # noqa: SLF001 -- the parser is the thing under test
    monkeypatch.setattr(sys, "platform", "win32")

    assert file_stamp.storage_of(tmp_path / "disk.raw", mounts) is None
    assert file_stamp.stamp_of(tmp_path / "disk.raw", mounts) is None
