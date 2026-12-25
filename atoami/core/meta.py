# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a capability directory records about itself: the store's file name and the reading of ``_meta.json``.

Kept apart from the scheduler, which writes ``_meta.json``, so that the readers of it (the MCP server among them) do not
import the scheduler (docs/design/09-result-store.md「_meta.jsonスキーマ」).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from atoami.atomic_io import BRIEF_MISSING_WAIT, read_text_with_retry

if TYPE_CHECKING:
    from pathlib import Path

#: The one normalized store a capability directory owns (docs/design/09-result-store.md
#: 「_meta.jsonスキーマ」). A completed entry naming anything else does not describe this
#: capability's own output, whatever the file it names happens to contain.
NORMALIZED_DB_FILENAME = "normalized.sqlite"


def load_meta_json(path: Path) -> dict[str, object]:
    """Read a capability's ``_meta.json``; ``{}`` when there is none or it does not hold an object."""
    # Read without asking ``exists()`` first: that one look can fall on a replacement. A capability that was never analyzed has
    # no directory, and discovery asks after every one of them, so only a file missing from an existing directory is waited for.
    try:
        text = read_text_with_retry(path, missing_waits=BRIEF_MISSING_WAIT if path.parent.is_dir() else ())
    except (FileNotFoundError, NotADirectoryError):
        return {}
    loaded = json.loads(text)
    return loaded if isinstance(loaded, dict) else {}


def completed_runner_entries(meta: dict[str, object]) -> list[dict[str, object]]:
    """Return the ``runners[]`` elements ``_meta.json`` records as completed."""
    runners = meta.get("runners")
    if not isinstance(runners, list):
        return []
    return [item for item in runners if isinstance(item, dict) and item.get("status") == "completed"]
