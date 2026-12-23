# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Wall-clock seconds spent in each named stage of one operation, for its operations-log entry (docs/design/09-result-store.md)."""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


class StageClock:
    """Accumulates the seconds each named stage took; a stage that raises is still counted."""

    def __init__(self) -> None:
        self._seconds: dict[str, float] = {}

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        finally:
            self._seconds[name] = self._seconds.get(name, 0.0) + (time.monotonic() - started)

    def as_details(self) -> dict[str, float]:
        """The stages in the order they first ran, in seconds to the millisecond."""
        return {name: round(seconds, 3) for name, seconds in self._seconds.items()}
