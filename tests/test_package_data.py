# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The data files the package reads at run time are shipped in the wheel."""

from __future__ import annotations

import tomllib
from pathlib import Path


def test_every_data_file_of_the_package_is_declared_as_package_data() -> None:
    """A data file missing from `package-data` is absent from a built wheel, and importing the package then fails."""
    declared = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]["package-data"]
    for path in sorted(Path("atoami").rglob("*")):
        if not path.is_file() or path.suffix in {".py", ".pyc"} or "__pycache__" in path.parts:
            continue
        shipped = any(
            path.is_relative_to(Path(*package.split("."))) and path.relative_to(Path(*package.split("."))).match(pattern)
            for package, patterns in declared.items()
            for pattern in patterns
        )
        assert shipped, f"{path} is not listed in [tool.setuptools.package-data]"
