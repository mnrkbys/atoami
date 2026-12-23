# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Test support for ``sevenzip.*``: the real 7-Zip when there is one, and the archives the tests make with it."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.installed_tools import configured_tool

#: Names a 7-Zip command line to test with, for a host where ``setup-tools`` has not recorded one in ``config/tools.yaml``.
_ENVIRONMENT = "ATOAMI_TEST_7ZZ"


def installed() -> Path | None:
    """The 7-Zip the tests run: the one named by the environment, else the one ``config/tools.yaml`` points at."""
    if named := os.environ.get(_ENVIRONMENT):
        return Path(named) if Path(named).is_file() else None
    path = configured_tool("sevenzip")
    return path if path is not None and path.is_file() else None


def make(executable: Path, archive: Path, files: dict[str, bytes], *switches: str) -> Path:
    """An archive of ``files`` (relative names) made by 7-Zip; its type follows the archive's extension."""
    source = archive.parent / f"{archive.name}.source"
    for name, content in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    archive.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # noqa: S603 -- the test's own archive
        [str(executable), "a", "-bso0", "-bsp0", *switches, str(archive), "."], cwd=source, check=True, capture_output=True, stdin=subprocess.DEVNULL
    )
    for path in sorted(source.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    source.rmdir()
    return archive
