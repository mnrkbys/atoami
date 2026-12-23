# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

import atoami.version as version_module


def test_validate_version_format_accepts_yyyy_mm_micro() -> None:
    assert version_module.validate_version_format("2026.5.0", source="test") == "2026.5.0"
    assert version_module.validate_version_format("2026.12.23", source="test") == "2026.12.23"
    assert version_module.validate_version_format("2026.1.0", source="test") == "2026.1.0"
    assert version_module.validate_version_format("2026.10.0", source="test") == "2026.10.0"
    assert version_module.validate_version_format("2026.5.10", source="test") == "2026.5.10"


def test_validate_version_format_accepts_pre_release_suffix() -> None:
    for value in ("2026.12.0a1", "2026.12.0b1", "2026.12.0rc1", "2026.12.3a12", "2027.1.0rc10"):
        assert version_module.validate_version_format(value, source="test") == value
    assert version_module.validate_version_format("  2026.12.0a1\n", source="test") == "2026.12.0a1"


def test_validate_version_format_rejects_malformed_pre_release_suffix() -> None:
    for value in (
        "2026.12.0a",  # no number
        "2026.12.0a0",  # the number starts at 1
        "2026.12.0a01",  # no zero padding
        "2026.12.0alpha1",  # only the PEP 440 short spellings
        "2026.12.0-alpha.1",
        "2026.12.0-a1",
        "2026.12.0.a1",
        "2026.12.0A1",  # canonical form is lower case
        "2026.12.0a1b2",
        "2026.12.0a1.dev1",
        "2026.12.0a1.post1",
        "2026.12.0a1+local",
        "2026.12.0c1",
        "v2026.12.0a1",
        "2026.12.0a1\uff19",  # a non-ASCII digit
        "2026.12.0a\u0661",  # an Arabic-Indic digit
        "\uff12026.12.0",
    ):
        with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
            version_module.validate_version_format(value, source="test")


def test_error_message_names_the_pre_release_form() -> None:
    with pytest.raises(ValueError, match=r"expected YYYY\.MM\.MICRO with an optional aN, bN or rcN suffix"):
        version_module.validate_version_format("2026.12", source="test")


def test_version_file_holds_a_valid_canonical_pep440_version() -> None:
    from packaging.version import Version  # noqa: PLC0415 -- only this test needs it

    value = (Path(version_module.__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    assert version_module.validate_version_format(value, source="VERSION") == value
    assert str(Version(value)) == value


def test_validate_version_format_rejects_zero_padded_or_out_of_range_month() -> None:
    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026.05.0", source="test")

    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026.0.0", source="test")

    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026.13.0", source="test")


def test_validate_version_format_rejects_zero_padded_micro() -> None:
    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026.5.01", source="test")

    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026.5.00", source="test")


def test_validate_version_format_rejects_invalid_suffixes() -> None:
    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026.5.0.post1", source="test")

    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("20260520", source="test")

    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("2026-05-20", source="test")

    with pytest.raises(ValueError, match="E_VERSION_FORMAT_INVALID"):
        version_module.validate_version_format("20260520.post1", source="test")


def test_get_version_reads_and_validates_version_file() -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        version_file = Path(temp_dir) / "VERSION"
        version_file.write_text("2026.5.1\n", encoding="utf-8")

        with patch.object(version_module, "_find_version_file", return_value=version_file):
            assert version_module.get_version() == "2026.5.1"


def test_get_version_uses_metadata_when_file_missing() -> None:
    with (
        patch.object(version_module, "_find_version_file", return_value=None),
        patch.object(version_module.metadata, "version", return_value="2026.5.2"),
    ):
        assert version_module.get_version() == "2026.5.2"


def test_get_version_raises_when_metadata_missing() -> None:
    with (
        patch.object(version_module, "_find_version_file", return_value=None),
        patch.object(
            version_module.metadata,
            "version",
            side_effect=version_module.metadata.PackageNotFoundError,
        ),
        pytest.raises(RuntimeError, match="E_VERSION_NOT_FOUND"),
    ):
        version_module.get_version()
