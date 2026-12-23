# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Check the generated tables of docs/supported-artifacts.md against the configuration and the code."""

import subprocess
import sys
from pathlib import Path


def test_supported_artifacts_tables_are_current() -> None:
    generator = Path(__file__).resolve().parents[1] / "scripts" / "supported_artifacts" / "generate.py"
    subprocess.run([sys.executable, str(generator), "--check"], check=True)  # noqa: S603 -- repository-owned generator
