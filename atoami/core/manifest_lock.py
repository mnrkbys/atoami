# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The case manifest lock: what keeps two writers of ``case.yaml`` from losing each other's change.

``case.yaml`` is read whole and written back whole. ``run.lock`` already serializes every writer that
holds it, but the promotion of a memory dump writes ``case.yaml`` without it, so the write itself is
guarded by this lock (docs/design/07-job-scheduler.md「ケース定義の書き込みロック」, ADR-0092).
It is an OS lock, so it is released when its holder dies and never leaves a stale file to clear.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from atoami.core.output_links import require_no_links
from atoami.runners import file_lock

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

MANIFEST_LOCK_FILENAME = "manifest.lock"


def manifest_lock_path(case_dir: Path) -> Path:
    """Return the path of the case manifest lock."""
    return case_dir / MANIFEST_LOCK_FILENAME


@contextmanager
def manifest_lock(case_dir: Path) -> Iterator[None]:
    """Hold the manifest lock for the block, waiting for another holder to let go.

    A writer that holds ``run.lock`` takes this one second and only around its final read-modify-write.
    Nothing inside the block may take ``run.lock``: the order is fixed so the two never deadlock.
    """
    require_no_links(case_dir, manifest_lock_path(case_dir))
    with file_lock.exclusive(manifest_lock_path(case_dir)):
        yield
