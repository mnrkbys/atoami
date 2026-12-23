# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Stand-in Hayabusa output that follows the ``atoami`` profile: every row names its EVTX file (``EvtxFile``) and has ``AllFieldInfo``."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path


def with_evtx_file(text: str, evtx_dir: Path) -> str:
    """``text`` with ``EvtxFile`` (the full path of a ``Security.evtx`` in ``evtx_dir``) on every JSON object line that has none."""
    lines = []
    for line in text.splitlines(keepends=True):
        try:
            event = json.loads(line)
        except ValueError:
            lines.append(line)
            continue
        if isinstance(event, dict) and not ({"EvtxFile", "AllFieldInfo"} <= event.keys()):
            ending = line[len(line.rstrip("\r\n")) :]
            line = json.dumps({"EvtxFile": str(evtx_dir / "Security.evtx"), "AllFieldInfo": {}, **event}, ensure_ascii=False) + ending  # noqa: PLW2901
        lines.append(line)
    return "".join(lines)


def write_verbose(output_path: Path, evtx_dir: Path, text: str, **kwargs: Any) -> None:  # noqa: ANN401 -- Path.write_text's own keywords
    """Write a stand-in Hayabusa output file: ``text`` as the tool's ``verbose`` profile would write it."""
    output_path.write_text(with_evtx_file(text, evtx_dir), **kwargs)
