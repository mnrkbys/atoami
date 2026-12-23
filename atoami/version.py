# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Version utilities for AtoAmi."""

from __future__ import annotations

import re
from importlib import metadata
from pathlib import Path

_PACKAGE_NAME = "atoami"
_CALVER_PATTERN = re.compile(r"^\d{4}\.(?:[1-9]|1[0-2])\.(?:0|[1-9]\d*)(?:(?:a|b|rc)[1-9]\d*)?$", re.ASCII)


def _find_version_file() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "VERSION"
        if candidate.is_file():
            return candidate
    return None


def validate_version_format(value: str, *, source: str) -> str:
    """Validate CalVer (YYYY.MM.MICRO with an optional aN, bN or rcN pre-release) and return normalized value."""
    normalized = value.strip()
    if _CALVER_PATTERN.fullmatch(normalized):
        return normalized

    msg = f"E_VERSION_FORMAT_INVALID: invalid version in {source}: {value!r}. expected YYYY.MM.MICRO with an optional aN, bN or rcN suffix (no zero padding)"
    raise ValueError(msg)


def get_version() -> str:
    """Return project version from source tree or installed package metadata."""
    version_file = _find_version_file()
    if version_file is not None:
        value = version_file.read_text(encoding="utf-8").strip()
        if value:
            return validate_version_format(value, source=str(version_file))

    try:
        dist_version = metadata.version(_PACKAGE_NAME)
    except metadata.PackageNotFoundError:
        msg = "E_VERSION_NOT_FOUND: VERSION file and package metadata are both unavailable"
        raise RuntimeError(msg) from None

    return validate_version_format(dist_version, source=f"metadata:{_PACKAGE_NAME}")


__version__ = get_version()
