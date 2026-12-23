# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: S101

from __future__ import annotations

from pathlib import Path
from typing import Self

import pytest

from atoami.tool_setup.settings import load_setup_tools_settings


def test_load_setup_tools_settings_raises_when_file_missing(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="E_SETUP_CONFIG_NOT_FOUND"):
        load_setup_tools_settings(tmp_path / "missing-setup-tools.yaml")


def test_load_setup_tools_settings_raises_when_path_is_none() -> None:
    with pytest.raises(FileNotFoundError, match="E_SETUP_CONFIG_NOT_FOUND"):
        load_setup_tools_settings(None)


def test_load_setup_tools_settings_parses_valid_config(tmp_path: Path) -> None:
    config_path = tmp_path / "setup-tools.yaml"
    config_path.write_text(
        """
tools:
  hayabusa:
    release_url: https://example.invalid/hayabusa/releases
  evtx_dump:
    release_url: https://example.invalid/evtx/releases
  eztools:
    download_base_url: https://example.invalid/net/
    dotnet_releases_url: https://example.invalid/10.0/releases.json
  volatility3:
    pip_package: volatility3
    extra_pip_packages: [pycryptodome, yara-python]
    linux_symbols_url: https://example.invalid/vol3-symbols
""".strip()
        + "\n",
        encoding="utf-8",
    )

    settings = load_setup_tools_settings(config_path)

    assert settings.hayabusa.release_url == "https://example.invalid/hayabusa/releases"
    assert settings.evtx_dump.release_url == "https://example.invalid/evtx/releases"
    assert settings.eztools.download_base_url == "https://example.invalid/net/"
    assert settings.eztools.dotnet_releases_url == "https://example.invalid/10.0/releases.json"
    assert settings.volatility3.pip_package == "volatility3"


@pytest.mark.parametrize("removed_key", ["downloader_url", "dotnet_install_script_url", "dotnet_channel"])
def test_the_eztools_keys_for_the_removed_downloaders_are_rejected(tmp_path: Path, removed_key: str) -> None:
    """Get-ZimmermanTools and dotnet-install.sh are not run any more, so their settings are unknown keys (no compatibility layer)."""
    config_path = tmp_path / "setup-tools.yaml"
    config_path.write_text(f"tools:\n  eztools:\n    {removed_key}: x\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_SETUP_CONFIG_INVALID"):
        load_setup_tools_settings(config_path)


def test_the_block_of_the_retired_ntfs_log_tracker_is_rejected(tmp_path: Path) -> None:
    """NTFS Log Tracker is no longer installed (ADR-0056), so its block is an unknown key (no compatibility layer)."""
    config_path = tmp_path / "setup-tools.yaml"
    config_path.write_text("tools:\n  ntfs_log_tracker:\n    folder_url: https://example.invalid/folder\n", encoding="utf-8")

    with pytest.raises(ValueError, match="E_SETUP_CONFIG_INVALID"):
        load_setup_tools_settings(config_path)


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self._payload = text.encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_load_setup_tools_settings_rejects_invalid_schema(tmp_path: Path) -> None:
    config_path = tmp_path / "setup-tools.yaml"
    config_path.write_text(
        """
tools:
  hayabusa:
    unknown_key: true
""".strip()
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="E_SETUP_CONFIG_INVALID"):
        load_setup_tools_settings(config_path)


def test_loading_a_broken_setup_tools_config_reports_the_error_code(tmp_path: Path) -> None:
    """5章「設定ファイルの読み込みエラー」: 構文エラーは E_SETUP_CONFIG_INVALID とする。"""
    settings_path = tmp_path / "setup_tools.yaml"
    settings_path.write_text("tools: [", encoding="utf-8")

    with pytest.raises(ValueError, match="E_SETUP_CONFIG_INVALID"):
        load_setup_tools_settings(settings_path)


def test_loading_a_setup_tools_config_that_is_not_a_mapping_reports_the_error_code(tmp_path: Path) -> None:
    """5章: マッピング以外の内容を既定値へ縮退させない。"""
    settings_path = tmp_path / "setup_tools.yaml"
    settings_path.write_text("- a\n- b\n", encoding="utf-8")

    with pytest.raises(TypeError, match="E_SETUP_CONFIG_INVALID"):
        load_setup_tools_settings(settings_path)
