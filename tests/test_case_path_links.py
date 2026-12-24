# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``require_path_within`` and links that cannot be followed (docs/design/04-case-artifact-management.md)."""

from __future__ import annotations

from pathlib import Path

import pytest

from atoami.core.case import require_path_within


def _resolve_as_windows_does(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-strict ``resolve`` returns the path as it is, so it says nothing about a circular link."""
    real_resolve = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:  # noqa: FBT001, FBT002 -- Path.resolve's signature
        return real_resolve(path, strict=True) if strict else path.absolute()

    monkeypatch.setattr(Path, "resolve", resolve)


def test_a_circular_link_is_refused_where_a_non_strict_resolve_says_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path.resolve()
    (root / "loop").symlink_to(root / "loop", target_is_directory=True)
    _resolve_as_windows_does(monkeypatch)

    with pytest.raises(ValueError, match="E_CASE_SCHEMA_INVALID"):
        require_path_within(root, root / "loop" / "inner", label="output")


def test_a_link_to_a_missing_target_inside_the_root_is_still_accepted(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    (root / "later").symlink_to(root / "not-yet", target_is_directory=True)

    assert require_path_within(root, root / "later" / "inner", label="output") == root / "later" / "inner"
