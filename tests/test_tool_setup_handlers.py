# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
from __future__ import annotations

# ruff: noqa: S101
import hashlib
import io
import os
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from atoami.runners.catalog import RUNNER_DISPATCH_TABLE
from atoami.runners.evtx.hayabusa import read_rules_commit
from atoami.tool_setup import base
from atoami.tool_setup.handlers.evtx_dump import EvtxDumpSetupHandler
from atoami.tool_setup.handlers.eztools import EZToolsSetupHandler
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.handlers.pstrings import PstringsSetupHandler
from atoami.tool_setup.handlers.rg import RgSetupHandler
from atoami.tool_setup.handlers.volatility3 import Volatility3SetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import FakeUpstream, FakeUv, pinned_source, write_requirements_file
from tests.subprocess_support import patch_subprocess

_COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _hayabusa_zip(*members: tuple[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        for name, content in members:
            archive.writestr(name, content)
        archive.writestr("config/profiles.yaml", 'minimal:\n    Timestamp: "%Timestamp%"')
    return buffer.getvalue()


def test_hayabusa_install_updates_config_runs_update_rules_and_reports_the_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://example.invalid/hayabusa-2.0.0-win-x64.zip"
    payload = _hayabusa_zip(("hayabusa-2.0.0-win-x64.exe", "dummy"), ("rules/.git/HEAD", _COMMIT))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "hayabusa", "windows-x64", version="2.0.0", url=url, payload=payload)
    handler = HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr(handler, "_run_update_rules", lambda _exe: "ok")

    result = handler.install(tools_root=tools_root, config_path=config_path)

    assert result.tool == "hayabusa"
    assert result.action == "install"
    assert result.details == f"version=2.0.0; update-rules=ok; rules_commit={_COMMIT}"
    assert [record.as_json() for record in result.artifacts] == [
        {"name": "windows-x64", "url": url, "sha256": hashlib.sha256(payload).hexdigest(), "version": "2.0.0"},
    ]
    assert result.sources is None

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["hayabusa"].endswith("/tools/hayabusa/2.0.0/hayabusa-2.0.0-win-x64.exe")


def test_hayabusa_install_without_a_readable_rules_commit_still_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The commit is a record, not a condition: a rules directory git cannot be read from is a warning."""
    url = "https://example.invalid/hayabusa-2.0.0-win-x64.zip"
    source = pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "hayabusa",
        "windows-x64",
        version="2.0.0",
        url=url,
        payload=_hayabusa_zip(("hayabusa-2.0.0-win-x64.exe", "dummy")),
    )
    handler = HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32")
    monkeypatch.setattr(handler, "_run_update_rules", lambda _exe: "ok")

    result = handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")

    assert result.details == "version=2.0.0; update-rules=ok"
    assert "rules_commit is not recorded" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({".git/HEAD": _COMMIT}, _COMMIT),
        ({".git/HEAD": "ref: refs/heads/main", ".git/refs/heads/main": f"{_COMMIT}\n"}, _COMMIT),
        ({".git/HEAD": "ref: refs/heads/main", ".git/packed-refs": f"# pack-refs\n{_COMMIT} refs/heads/main\n"}, _COMMIT),
        ({".git/HEAD": "ref: refs/heads/main"}, None),
        ({".git/HEAD": "not a commit"}, None),
        ({}, None),
    ],
    ids=["detached", "loose-ref", "packed-ref", "unresolved-ref", "garbage", "no-git-directory"],
)
def test_read_rules_commit_follows_head_to_the_commit(tmp_path: Path, files: dict[str, str], expected: str | None) -> None:
    for relative, content in files.items():
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text(content, encoding="utf-8")

    assert read_rules_commit(tmp_path) == expected


def test_hayabusa_install_invokes_update_rules_with_utf8_replace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "hayabusa",
        "windows-x64",
        version="3.9.0",
        url="https://example.invalid/hayabusa-3.9.0-win-x64.zip",
        payload=_hayabusa_zip(("hayabusa-3.9.0-win-x64.exe", "dummy")),
    )
    handler = HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"

    @dataclass
    class _Completed:
        returncode: int
        stdout: str
        stderr: str

    seen: dict[str, Any] = {}

    def _fake_run(*args: object, **kwargs: object) -> _Completed:
        seen["args"] = args
        seen["kwargs"] = kwargs
        return _Completed(returncode=0, stdout="ok", stderr="")

    patch_subprocess(monkeypatch, base, "run", _fake_run)

    result = handler.install(tools_root=tools_root, config_path=config_path)

    assert result.tool == "hayabusa"
    kwargs = seen["kwargs"]
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "replace"


def test_evtx_dump_install_updates_config_and_reports_the_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://example.invalid/evtx_dump-v0.11.2.exe"
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "evtx_dump", "windows-x64", version="0.11.2", url=url, payload=b"dummy")
    handler = EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"

    result = handler.install(tools_root=tools_root, config_path=config_path)

    assert result.tool == "evtx_dump"
    assert result.action == "install"
    assert result.details == "version=0.11.2"
    assert [record.as_json() for record in result.artifacts] == [
        {"name": "windows-x64", "url": url, "sha256": hashlib.sha256(b"dummy").hexdigest(), "version": "0.11.2"},
    ]

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    # The directory is named after the tool, like every other versioned installation
    # (docs/design/11-entrypoints.md「配置とバージョン」).
    assert loaded["tools"]["evtx_dump"].endswith("/tools/evtx_dump/0.11.2/evtx_dump-v0.11.2.exe")


_PSTRINGS_WINDOWS = "pstrings-v0.1.46-x86_64-pc-windows-msvc"
_PSTRINGS_LINUX = "pstrings-v0.1.46-x86_64-unknown-linux-gnu"
_ELF = b"\x7fELF" + bytes(60)


def _pstrings_zip(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        for name, content in members:
            archive.writestr(name, content)
    return buffer.getvalue()


def _pstrings_tarball(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in members:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def test_pstrings_install_places_only_the_executable_under_the_version_and_records_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive's own directory is dropped: tools.pstrings names <tools_root>/pstrings/<version>/pstrings.exe (11.1「実行環境に応じた取得物」)."""
    url = f"https://example.invalid/{_PSTRINGS_WINDOWS}.zip"
    payload = _pstrings_zip((f"{_PSTRINGS_WINDOWS}/pstrings.exe", b"exe"), (f"{_PSTRINGS_WINDOWS}/README.md", b"readme"))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "pstrings", "windows-x64", version="0.1.46", url=url, payload=payload)
    handler = PstringsSetupHandler(SetupToolsSettings(), source, platform="win32")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"

    result = handler.install(tools_root=tools_root, config_path=config_path)

    assert result.tool == "pstrings"
    assert result.details == "version=0.1.46"
    assert [record.as_json() for record in result.artifacts] == [
        {"name": "windows-x64", "url": url, "sha256": hashlib.sha256(payload).hexdigest(), "version": "0.1.46"},
    ]
    assert sorted(path.name for path in (tools_root / "pstrings" / "0.1.46").iterdir()) == ["pstrings.exe"]
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["pstrings"].endswith("/tools/pstrings/0.1.46/pstrings.exe")


def test_pstrings_linux_install_checks_the_elf_gives_it_execute_bits_and_starts_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"https://example.invalid/{_PSTRINGS_LINUX}.tar.gz"
    payload = _pstrings_tarball((f"{_PSTRINGS_LINUX}/pstrings", _ELF))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "pstrings", "linux-x86_64", version="0.1.46", url=url, payload=payload)
    handler = PstringsSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64")
    started: list[list[str]] = []
    monkeypatch.setattr(
        "atoami.tool_setup.handlers.archive_tool.run_setup_step",
        lambda command, **_kwargs: started.append(command),
    )
    tools_root = tmp_path / "tools"

    handler.install(tools_root=tools_root, config_path=tmp_path / "config.yaml")

    executable = tools_root / "pstrings" / "0.1.46" / "pstrings"
    assert os.name == "nt" or executable.stat().st_mode & 0o111 == 0o111  # no execute bit on Windows
    assert started, "pstrings --version was not run"
    assert started[0][1:] == ["--version"]
    assert Path(started[0][0]).name == "pstrings"


def test_pstrings_linux_install_that_does_not_start_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-023: a failed --version leaves the installed version and tools.yaml as they were."""
    url = f"https://example.invalid/{_PSTRINGS_LINUX}.tar.gz"
    payload = _pstrings_tarball((f"{_PSTRINGS_LINUX}/pstrings", _ELF))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "pstrings", "linux-x86_64", version="0.1.46", url=url, payload=payload)
    handler = PstringsSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64")

    def _fail(*_args: object, **_kwargs: object) -> None:
        msg = "E_SETUP_INSTALL_FAILED: pstrings did not start"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.tool_setup.handlers.archive_tool.run_setup_step", _fail)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED"):
        handler.install(tools_root=tools_root, config_path=config_path)

    assert not (tools_root / "pstrings" / "0.1.46").exists()
    assert not config_path.exists()


def test_pstrings_linux_install_of_a_file_that_is_not_an_elf_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-022."""
    url = f"https://example.invalid/{_PSTRINGS_LINUX}.tar.gz"
    payload = _pstrings_tarball((f"{_PSTRINGS_LINUX}/pstrings", b"#!/bin/sh"))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "pstrings", "linux-x86_64", version="0.1.46", url=url, payload=payload)
    handler = PstringsSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: pstrings executable is not an ELF file"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")

    assert not (tmp_path / "tools" / "pstrings" / "0.1.46").exists()


@pytest.mark.parametrize("kind", ["zip", "tar"])
def test_pstrings_archive_with_an_escaping_member_is_refused_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    if kind == "zip":
        url = f"https://example.invalid/{_PSTRINGS_WINDOWS}.zip"
        payload = _pstrings_zip((f"{_PSTRINGS_WINDOWS}/pstrings.exe", b"exe"), ("../escaped", b"x"))
        handler_args = {"platform": "win32"}
        key = "windows-x64"
    else:
        url = f"https://example.invalid/{_PSTRINGS_LINUX}.tar.gz"
        payload = _pstrings_tarball((f"{_PSTRINGS_LINUX}/pstrings", _ELF), ("../escaped", b"x"))
        handler_args = {"platform": "linux", "machine": "x86_64"}
        key = "linux-x86_64"
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "pstrings", key, version="0.1.46", url=url, payload=payload)
    handler = PstringsSetupHandler(SetupToolsSettings(), source, **handler_args)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: .* could not be unpacked safely"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")

    assert not (tmp_path / "tools" / "pstrings" / "0.1.46").exists()


def test_pstrings_archive_without_the_executable_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"https://example.invalid/{_PSTRINGS_WINDOWS}.zip"
    source = pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "pstrings",
        "windows-x64",
        version="0.1.46",
        url=url,
        payload=_pstrings_zip(("other/pstrings.exe", b"exe")),
    )
    handler = PstringsSetupHandler(SetupToolsSettings(), source, platform="win32")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: pstrings executable not found"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")


def test_pstrings_is_refused_on_a_host_no_build_runs_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-021: refused before the lock is read, so even a missing lock does not change the answer."""
    handler = PstringsSetupHandler(SetupToolsSettings(), SetupLockSource(tmp_path / "missing.yaml"), platform="linux", machine="riscv64")
    upstream = FakeUpstream(monkeypatch)

    assert handler.unavailable_reason() is not None
    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")
    assert upstream.requests == []


def _volatility3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: SetupToolsSettings | None = None
) -> tuple[Volatility3SetupHandler, FakeUv]:
    uv = FakeUv(monkeypatch)
    source = write_requirements_file(tmp_path / "volatility3-requirements.txt")
    return Volatility3SetupHandler(settings or SetupToolsSettings(), source), uv


def test_volatility3_install_syncs_the_venv_to_the_requirements_file_and_records_vol(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uv = _volatility3(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"

    result = handler.install(tools_root=tools_root, config_path=config_path)

    venv_dir = tools_root / "volatility3" / "venv"
    requirements = tmp_path / "volatility3-requirements.txt"
    assert result.tool == "volatility3"
    assert result.action == "install"
    assert result.artifacts == []
    assert result.sources == {
        "requirements": requirements.as_posix(),
        "requirements_sha256": hashlib.sha256(requirements.read_bytes()).hexdigest(),
        "uv": "uv-fake",
    }
    assert result.details == (
        f"packages=pefile==2024.8.26,volatility3==2.28.2; linux_symbols=deferred:{SetupToolsSettings().volatility3.linux_symbols_url}"
    )
    assert uv.created == [venv_dir]
    assert uv.synced == [(venv_dir / "bin" / "python", requirements)]
    assert uv.compiled_for == [], "install resolves nothing"
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert loaded["tools"]["volatility3"].endswith("/tools/volatility3/venv/bin/vol")


def test_volatility3_update_syncs_again_and_reuses_the_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uv = _volatility3(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)

    result = handler.update(tools_root=tools_root, config_path=config_path)

    assert (result.tool, result.action) == ("volatility3", "update")
    assert len(uv.created) == 1, "the venv is not rebuilt on every run"
    assert len(uv.synced) == 2


def test_volatility3_install_reads_the_requirements_file_not_the_pip_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """pip_package and extra_pip_packages are what `pin` resolves from; install installs the file."""
    settings = SetupToolsSettings.model_validate({"volatility3": {"pip_package": "other", "extra_pip_packages": ["plugin-a", "plugin-b"]}})
    handler, uv = _volatility3(tmp_path, monkeypatch, settings)

    result = handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")

    assert result.details.startswith("packages=pefile==2024.8.26,volatility3==2.28.2;")
    assert uv.compiled_for == []
    assert settings.volatility3.requirement_specs() == ["other", "plugin-a", "plugin-b"]


def test_eztools_install_refuses_a_platform_it_has_no_path_for(tmp_path: Path) -> None:
    """11.1「部分失敗」: a platform the handler cannot install on is E_SETUP_NOT_IMPLEMENTED, before any download."""
    handler = EZToolsSetupHandler(SetupToolsSettings(), SetupLockSource(tmp_path / "missing.lock.yaml"), platform="darwin")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "config.yaml")

    assert not (tmp_path / "tools").exists()


#: The runners whose tool comes from the EZ Tools distribution.
_EZ_TOOLS_RUNNERS = (
    "atoami.runners.prefetch.pecmd.PECmdRunner",
    "atoami.runners.registry.recmd.RECmdRunner",
    "atoami.runners.registry.amcache_parser.AmcacheParserRunner",
    "atoami.runners.registry.amcache_parser.AmcacheParserChildTableRunner",
    "atoami.runners.lnk.lecmd.LECmdRunner",
    "atoami.runners.jumplist.jlecmd.JLECmdRunner",
    "atoami.runners.disk.mftecmd.MFTECmdRunner",
)


def test_eztools_records_a_key_for_every_ez_tools_runner() -> None:
    """Every EZ Tools runner's required_tool_key is a key the eztools install records.

    AmcacheParserRunner needs tools.amcache_parser, which the handler did not record, so
    a fresh setup left that runner failing with E_CONFIG_TOOL_AMCACHE_PARSER_REQUIRED.
    """
    required = {RUNNER_DISPATCH_TABLE[name].required_tool_key for name in _EZ_TOOLS_RUNNERS}

    assert set(EZToolsSetupHandler._KNOWN_TOOLS) == required


_RG_WINDOWS = "ripgrep-15.2.0-x86_64-pc-windows-msvc"
_RG_LINUX = "ripgrep-15.2.0-x86_64-unknown-linux-musl"


def test_rg_install_places_only_the_executable_under_the_version_and_records_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The archive's own directory (with its docs and completions) is dropped: ``tools.rg`` names ``<tools_root>/rg/<version>/rg.exe``."""
    url = f"https://example.invalid/{_RG_WINDOWS}.zip"
    payload = _pstrings_zip((f"{_RG_WINDOWS}/rg.exe", b"exe"), (f"{_RG_WINDOWS}/doc/rg.1", b"man"), (f"{_RG_WINDOWS}/README.md", b"readme"))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "rg", "windows-x64", version="15.2.0", url=url, payload=payload)
    handler = RgSetupHandler(SetupToolsSettings(), source, platform="win32")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "config.yaml"

    result = handler.install(tools_root=tools_root, config_path=config_path)

    assert (result.tool, result.details) == ("rg", "version=15.2.0")
    assert sorted(path.name for path in (tools_root / "rg" / "15.2.0").iterdir()) == ["rg.exe"]
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"]["rg"].endswith("/tools/rg/15.2.0/rg.exe")


def test_rg_linux_install_takes_the_musl_archive_checks_the_elf_and_starts_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"https://example.invalid/{_RG_LINUX}.tar.gz"
    payload = _pstrings_tarball((f"{_RG_LINUX}/rg", _ELF), (f"{_RG_LINUX}/complete/_rg", b"completion"))
    source = pinned_source(tmp_path, FakeUpstream(monkeypatch), "rg", "linux-x86_64", version="15.2.0", url=url, payload=payload)
    handler = RgSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64")
    started: list[list[str]] = []
    monkeypatch.setattr("atoami.tool_setup.handlers.archive_tool.run_setup_step", lambda command, **_kwargs: started.append(command))
    tools_root = tmp_path / "tools"

    handler.install(tools_root=tools_root, config_path=tmp_path / "config.yaml")

    executable = tools_root / "rg" / "15.2.0" / "rg"
    assert os.name == "nt" or executable.stat().st_mode & 0o111 == 0o111  # no execute bit on Windows
    assert [command[1:] for command in started] == [["--version"]]
