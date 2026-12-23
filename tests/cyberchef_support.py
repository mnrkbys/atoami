# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Test support for ``cyberchef.bake``: a stand-in install for acceptance, and the real one when ``config/tools.yaml`` points at one.

Acceptance reads no installation for the recipe (the operations are the packaged roster), only checks that Node.js and a CyberChef
package are recorded and there, so a file and a directory holding CyberChef's ``package.json`` are all a test of the request's checks
needs. A test that runs the job itself uses the configured Node.js and CyberChef and skips without them.
"""

from __future__ import annotations

import json
from pathlib import Path

from atoami.runners.files.cyberchef_ops import INSTALLED_PACKAGE
from tests.installed_tools import configured_tool


def stand_in_install(tmp_path: Path) -> dict[str, str]:
    """``tools.yaml`` entries for ``node`` and ``cyberchef`` that acceptance accepts (nothing is run): a file, and a directory with the package."""
    directory = tmp_path / "stand-in-cyberchef"
    package = directory / INSTALLED_PACKAGE
    package.parent.mkdir(parents=True, exist_ok=True)
    package.write_text(json.dumps({"name": "cyberchef", "version": "0.0.0"}), encoding="utf-8")
    node = tmp_path / "stand-in-node"
    node.write_text("", encoding="utf-8")
    return {"node": str(node), "cyberchef": str(directory)}


def installed() -> tuple[Path, Path] | None:
    """The Node.js and the CyberChef directory ``config/tools.yaml`` points at, if both are there."""
    node, cyberchef = configured_tool("node"), configured_tool("cyberchef")
    if node is None or cyberchef is None or not node.is_file() or not (cyberchef / INSTALLED_PACKAGE).is_file():
        return None
    return node, cyberchef
