# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Allow running atoami.cli as a module: python -m atoami.cli."""

from __future__ import annotations

from atoami.cli import main


def _entry_point() -> None:
    """Entry point when running as ``python -m atoami.cli``."""
    raise SystemExit(main())


if __name__ == "__main__":
    _entry_point()
