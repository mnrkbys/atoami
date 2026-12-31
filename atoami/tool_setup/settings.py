# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Settings loader for setup-tools command."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from atoami.vocabulary import load_yaml


class HayabusaSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/Yamato-Security/hayabusa/releases"


class EvtxDumpSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/omerbenamram/evtx/releases"


class PstringsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/mnrkbys/pstrings/releases"


class JunteiSettings(BaseModel):
    """Where Juntei's releases are."""

    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/Yamato-Security/juntei/releases"


class RgSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/BurntSushi/ripgrep/releases"


class YaraXSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/VirusTotal/yara-x/releases"


class SevenzipSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/ip7z/7zip/releases"


class YaraForgeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/YARAHQ/yara-forge/releases"


class CapaSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/mandiant/capa/releases"


class FlossSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    release_url: str = "https://github.com/mandiant/flare-floss/releases"


class DieSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Windows only: ``pin`` fixes ``die_win64_<version>.zip`` of this repository's releases; Linux takes no release (it finds ``diec`` on ``PATH``).
    release_url: str = "https://github.com/horsicq/DIE-engine/releases"


class CyberchefSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Where ``pin`` finds Node.js: ``<node_dist_url>index.json`` and ``<node_dist_url>v<version>/SHASUMS256.txt``. CyberChef's packages
    #: are fixed by ``config/cyberchef/package-lock.json``, not by this.
    node_dist_url: str = "https://nodejs.org/dist/"
    #: The Node.js version line ``pin`` takes the newest LTS of: the range CyberChef supports (24 up to, not including, 27; ADR-0183).
    node_major: int = Field(default=26, ge=1)


class EZToolsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: ``setup-tools pin`` fetches each tool as ``<download_base_url><Tool>.zip``; Windows and
    #: Linux take the same archives (design ch.5「EZ ToolsのLinuxでの実行」).
    download_base_url: str = "https://download.ericzimmermanstools.com/net/"
    #: Linux: where ``pin`` finds the latest .NET runtime, its tarball URL and Microsoft's
    #: SHA-512. The channel in the URL is the .NET the archives target (``net10.0``).
    dotnet_releases_url: str = "https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json"


class Volatility3Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: What ``setup-tools pin --tool volatility3`` resolves into config/volatility3-requirements.txt;
    #: ``install`` and ``update`` read that file, not these.
    pip_package: str = "volatility3"
    extra_pip_packages: list[str] = Field(default_factory=lambda: ["pycryptodome<4", "yara-python", "capstone"])
    linux_symbols_url: str = "https://github.com/Abyss-W4tcher/volatility3-symbols"

    def requirement_specs(self) -> list[str]:
        """``pip_package`` and the extras, each once, in the order configured."""
        return list(dict.fromkeys([self.pip_package, *self.extra_pip_packages]))


class SdistPackage(BaseModel):
    """A package ``setup-tools`` may build from its source distribution, bound to the one distribution that was reviewed (ADR-0200)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
    version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._!+-]*$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SpeakeasySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: What ``setup-tools pin --tool speakeasy`` resolves into config/speakeasy-requirements.txt; ``install`` and ``update`` read that file, not these.
    pip_package: str = "speakeasy-emulator"
    extra_pip_packages: list[str] = Field(default_factory=list)
    #: The only packages that may come from a source distribution, each bound to the sdist whose ``setup.py`` was read: ``lznt1`` 0.2 has no
    #: wheel and declares no dependencies (ADR-0200).
    sdist_packages: list[SdistPackage] = Field(
        default_factory=lambda: [
            SdistPackage(name="lznt1", version="0.2", sha256="fdc59b57d462003038d572b17e165aa3c8f91a33df68948a344969a2896bc2ea")
        ],
    )

    @field_validator("pip_package", "extra_pip_packages")
    @classmethod
    def _no_extras(cls, value: str | list[str]) -> str | list[str]:
        """A requirement asking for an extra is refused: the pin reads each package's requirements without any extra (ADR-0200)."""
        if any("[" in item for item in ([value] if isinstance(value, str) else value)):
            msg = "a speakeasy requirement may not select an extra"
            raise ValueError(msg)
        return value

    def requirement_specs(self) -> list[str]:
        """``pip_package`` and the extras, each once; ``setuptools`` too when a package is built, since it is the build backend pinned beside them."""
        build_backend = ["setuptools"] if self.sdist_packages else []
        return list(dict.fromkeys([self.pip_package, *self.extra_pip_packages, *build_backend]))


class MemProcFSSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Where ``pin`` finds the release archives MemProcFS is installed from (ADR-0231).
    release_url: str = "https://github.com/ufrisk/MemProcFS/releases"


class TesseractSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Where ``pin`` finds upstream's Windows installer.
    release_url: str = "https://github.com/tesseract-ocr/tesseract/releases"
    #: Linux: the AppImage upstream's installation guide points to, one person's distribution rather than upstream's (ADR-0310).
    appimage_release_url: str = "https://github.com/AlexanderP/tesseract-appimage/releases"
    #: The language data is ``<tessdata_url>/<tessdata_ref>/<language>.traineddata``.
    tessdata_url: str = "https://github.com/tesseract-ocr/tessdata_fast/raw"
    tessdata_ref: str = Field(default="4.1.0", pattern=r"^[0-9]+(\.[0-9]+)+$")


class SetupToolsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hayabusa: HayabusaSettings = Field(default_factory=HayabusaSettings)
    evtx_dump: EvtxDumpSettings = Field(default_factory=EvtxDumpSettings)
    pstrings: PstringsSettings = Field(default_factory=PstringsSettings)
    rg: RgSettings = Field(default_factory=RgSettings)
    juntei: JunteiSettings = Field(default_factory=JunteiSettings)
    yara_x: YaraXSettings = Field(default_factory=YaraXSettings)
    yara_forge: YaraForgeSettings = Field(default_factory=YaraForgeSettings)
    capa: CapaSettings = Field(default_factory=CapaSettings)
    floss: FlossSettings = Field(default_factory=FlossSettings)
    die: DieSettings = Field(default_factory=DieSettings)
    cyberchef: CyberchefSettings = Field(default_factory=CyberchefSettings)
    eztools: EZToolsSettings = Field(default_factory=EZToolsSettings)
    volatility3: Volatility3Settings = Field(default_factory=Volatility3Settings)
    speakeasy: SpeakeasySettings = Field(default_factory=SpeakeasySettings)
    memprocfs: MemProcFSSettings = Field(default_factory=MemProcFSSettings)
    sevenzip: SevenzipSettings = Field(default_factory=SevenzipSettings)
    tesseract: TesseractSettings = Field(default_factory=TesseractSettings)


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    if not path.exists() or not path.is_file():
        msg = f"E_SETUP_CONFIG_NOT_FOUND: setup tools config not found: {path}"
        raise FileNotFoundError(msg)
    try:
        loaded = load_yaml(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        msg = f"E_SETUP_CONFIG_INVALID: cannot parse setup tools config {path}: {exc}"
        raise ValueError(msg) from exc

    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        msg = f"E_SETUP_CONFIG_INVALID: setup tools config must be a mapping: {path}"
        raise TypeError(msg)
    return loaded


def load_setup_tools_settings(path: Path | str | None) -> SetupToolsSettings:
    """Load setup tool settings from YAML and apply defaults for missing keys."""
    if path is None:
        msg = "E_SETUP_CONFIG_NOT_FOUND: setup tools config path is required"
        raise FileNotFoundError(msg)

    settings_path = path if isinstance(path, Path) else Path(path)
    loaded = _load_yaml_dict(settings_path)

    raw_tools = loaded.get("tools")
    if raw_tools is None:
        raw_tools = loaded
    if not isinstance(raw_tools, dict):
        msg = "E_SETUP_CONFIG_INVALID: setup tools config must be a mapping"
        raise TypeError(msg)

    try:
        return SetupToolsSettings.model_validate(raw_tools)
    except ValidationError as exc:
        msg = "E_SETUP_CONFIG_INVALID: invalid setup tools config"
        raise ValueError(msg) from exc
