# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The MemProcFS driver keeps the analysis host's time zone out of MemProcFS (docs/design/08-runner-contract.md「起動」, ADR-0279).

MemProcFS's Linux ``SystemTimeToFileTime`` converts a UTC time with ``mktime``, which reads it as local time. A stand-in for the
``memprocfs`` package does the same conversion, so the property is checked without MemProcFS or an image.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

DRIVER = Path(__file__).resolve().parents[1] / "atoami" / "runners" / "memory" / "memprocfs_driver" / "driver.py"

#: Loads the driver with a stand-in ``memprocfs`` whose ``Vmm`` prints how far ``mktime`` is from UTC, then stops.
SCRIPT = """
import calendar, importlib.util, sys, time, types

def vmm(arguments):
    moment = (2020, 6, 1, 12, 0, 0, 0, 0, 0)
    print(int(calendar.timegm(moment) - time.mktime(moment)))
    sys.exit(0)

sys.modules["memprocfs"] = types.SimpleNamespace(Vmm=vmm)
spec = importlib.util.spec_from_file_location("driver_under_test", sys.argv[1])
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
driver.load_leechcore = lambda: None  # the library of the package, which the stand-in does not have
driver.main(["--output-dir", sys.argv[2], "--", "-device", "image"])
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows MemProcFS converts with the Win32 API, and TZ is not set there")
@pytest.mark.parametrize("zone", ["UTC0", "JST-9", "EST5EDT"])
def test_memprocfs_is_opened_with_local_time_equal_to_utc(tmp_path: Path, zone: str) -> None:
    """MTZ-001."""
    completed = subprocess.run(  # noqa: S603 -- argv list: this interpreter and the script above
        [sys.executable, "-I", "-c", SCRIPT, str(DRIVER), str(tmp_path)],
        env={**os.environ, "TZ": zone},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "0"
