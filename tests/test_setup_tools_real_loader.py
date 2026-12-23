# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``library_loadable`` against the real dynamic loader, in a child process (14章 MPF-025, ADR-0210).

The rest of the suite replaces the loader (``tests/conftest.py``); these cases do not, because the point of loading the SONAME is that it agrees with
the loader where ``ctypes.util.find_library`` does not: a file that exists but cannot be loaded, and a file only the loader's search path reaches.
"""

# ruff: noqa: S101

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the dynamic loader of Linux")

_REPO = Path(__file__).resolve().parent.parent
_PROBE = """
import ctypes.util, sys
sys.path.insert(0, sys.argv[1])
from atoami.tool_setup.base import library_loadable
name = sys.argv[2]
print(library_loadable(name), ctypes.util.find_library(name.split(".so")[0].removeprefix("lib")))
"""


def _probe(name: str, library_dir: Path) -> tuple[str, str]:
    env = {**os.environ, "LD_LIBRARY_PATH": str(library_dir)}
    completed = subprocess.run(  # noqa: S603 -- the interpreter running these tests, with fixed arguments
        [sys.executable, "-I", "-c", _PROBE, str(_REPO), name], check=True, capture_output=True, text=True, env=env
    )
    loadable, found = completed.stdout.split()
    return loadable, found


def _loaded_library_path(soname: str) -> Path:
    """The file the loader resolved ``soname`` to in this process, read from the process's own memory map."""
    ctypes.CDLL(soname)
    for line in Path("/proc/self/maps").read_text(encoding="utf-8").splitlines():
        path = line.split(maxsplit=5)[-1] if line.count(" ") >= 5 else ""
        if Path(path).name.startswith(soname.split(".so", maxsplit=1)[0]) and ".so" in path:
            return Path(path)
    pytest.skip(f"cannot find the file of {soname}")


def test_a_file_that_exists_but_cannot_be_loaded_is_not_loadable(tmp_path: Path) -> None:
    (tmp_path / "libusb-1.0.so.0").write_bytes(b"not an ELF file")

    loadable, _ = _probe("libusb-1.0.so.0", tmp_path)

    assert loadable == "False"


def test_a_library_only_the_loader_s_search_path_reaches_is_loadable_though_find_library_does_not_see_it(tmp_path: Path) -> None:
    shutil.copy(_loaded_library_path("libm.so.6"), tmp_path / "libsetuptoolstest.so.7")

    loadable, found = _probe("libsetuptoolstest.so.7", tmp_path)

    assert loadable == "True"
    assert found == "None"


def test_a_library_that_exists_nowhere_is_not_loadable(tmp_path: Path) -> None:
    loadable, _ = _probe("libsetuptoolsabsent.so.9", tmp_path)

    assert loadable == "False"
