# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools`` for Detect It Easy (docs/design/11-entrypoints.md「Detect It Easyの導入」, ADR-0169, docs/design/14-quality-and-ops.md 14.55 FTL-014 and FTL-015).

Windows unpacks the pinned zip whole; Linux fetches nothing, reads no lock, and finds ``diec`` on ``PATH``. A ``diec`` that is
missing or does not run is a warning with exit code 0 and leaves ``tools.die`` as it was.
"""

from __future__ import annotations

import io
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

from atoami.tool_setup import base
from atoami.tool_setup.handlers import die as die_handler
from atoami.tool_setup.handlers.die import DieSetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import FakeUpstream, write_lock
from tests.subprocess_support import patch_subprocess

_URL = "https://example.invalid/die_win64_4.0.0.zip"


def _zip(*names: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, name.encode())
    return buffer.getvalue()


def _tools(config_path: Path) -> dict[str, str]:
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"] if config_path.exists() else {}


# --- FTL-015: Windows ----------------------------------------------------------------------------------------------------------


def test_windows_unpacks_the_pinned_zip_whole_and_records_diec_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-015: the Qt DLLs and the signature database go beside ``diec.exe`` under ``die/<version>/``; ``tools.die`` is ``diec.exe``."""
    upstream = FakeUpstream(monkeypatch)
    version = _Version(monkeypatch)
    digest = upstream.serve(_URL, _zip("diec.exe", "Qt5Core.dll", "db/PE/Microsoft.1.sg", "platforms/qwindows.dll"))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"die": {"windows-x64": ("4.0.0", _URL, digest)}})
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    result = DieSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "die" / "4.0.0"
    assert sorted(path.relative_to(installed).as_posix() for path in installed.rglob("*") if path.is_file()) == [
        "Qt5Core.dll",
        "db/PE/Microsoft.1.sg",
        "diec.exe",
        "platforms/qwindows.dll",
    ]
    assert result.installed_path == (installed / "diec.exe").as_posix()
    assert _tools(config_path)["die"] == result.installed_path
    # Started once, on the staged tree, before it was published.
    assert [argv[1:] for argv in version.argvs] == [["--version"]]
    assert Path(version.argvs[0][0]).name == "diec.exe"
    assert Path(version.argvs[0][0]).parent != installed
    assert [artifact.name for artifact in result.artifacts] == ["windows-x64"]


def test_a_diec_that_does_not_start_keeps_the_installed_version_and_tools_die(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-015: a missing Qt library fails ``diec.exe --version`` on the staged tree; the previous tree and ``tools.die`` are as they were."""
    upstream = FakeUpstream(monkeypatch)
    digest = upstream.serve(_URL, _zip("diec.exe", "Qt5Core.dll"))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"die": {"windows-x64": ("4.0.0", _URL, digest)}})
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    previous = tools_root / "die" / "4.0.0"
    previous.mkdir(parents=True)
    (previous / "diec.exe").write_text("the previous installation", encoding="utf-8")
    config_path.write_text(yaml.safe_dump({"tools": {"die": (previous / "diec.exe").as_posix()}}), encoding="utf-8")
    _Version(monkeypatch, returncode=3221225781, stderr="The code execution cannot proceed because Qt5Script.dll was not found")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: die did not start: .*Qt5Script"):
        DieSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert (previous / "diec.exe").read_text(encoding="utf-8") == "the previous installation"
    assert sorted(path.name for path in previous.iterdir()) == ["diec.exe"]
    assert _tools(config_path)["die"] == (previous / "diec.exe").as_posix()
    assert [path.name for path in (tools_root / "die").iterdir()] == ["4.0.0"]


def test_a_zip_without_diec_exe_is_refused_and_publishes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-015: the unpacked tree is checked before it is published."""
    upstream = FakeUpstream(monkeypatch)
    digest = upstream.serve(_URL, _zip("die.exe", "Qt5Core.dll"))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"die": {"windows-x64": ("4.0.0", _URL, digest)}})
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED"):
        DieSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert not (tools_root / "die" / "4.0.0").exists()
    assert "die" not in _tools(config_path)


def test_windows_needs_the_pin_like_every_other_tool(tmp_path: Path) -> None:
    """FTL-015: no lock entry is ``E_SETUP_NOT_PINNED`` on Windows."""
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {})

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED"):
        DieSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


def test_other_platforms_are_unavailable() -> None:
    """The host is neither Windows nor Linux."""
    handler = DieSetupHandler(SetupToolsSettings(), SetupLockSource(Path("missing.yaml")), platform="darwin")

    assert (handler.unavailable_reason() or "").startswith("E_SETUP_NOT_IMPLEMENTED")
    assert DieSetupHandler(SetupToolsSettings(), SetupLockSource(Path("missing.yaml")), platform="linux").unavailable_reason() is None
    assert DieSetupHandler(SetupToolsSettings(), SetupLockSource(Path("missing.yaml")), platform="win32").unavailable_reason() is None


# --- FTL-014: Linux --------------------------------------------------------------------------------------------------------------


class _Version:
    """Stands in for the ``--version`` runs of ``diec``, whatever the host: records every argv and answers as the plan says."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        returncode: int = 0,
        stdout: str = "Detect It Easy 4.0.0",
        stderr: str = "",
        error: OSError | None = None,
    ) -> None:
        self.argvs: list[list[str]] = []
        self._answer = (returncode, stdout, stderr)
        self._error = error
        patch_subprocess(monkeypatch, die_handler, "run", self._run)
        patch_subprocess(monkeypatch, base, "run", self._run)

    def _run(self, command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.argvs.append(list(command))
        if self._error is not None:
            raise self._error
        returncode, stdout, stderr = self._answer
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)


@pytest.fixture(params=["no-lock-file", "windows-only-lock"])
def lock_source(request: pytest.FixtureRequest, tmp_path: Path) -> SetupLockSource:
    """FTL-014: the result does not depend on the lock: none at all, or one with only Windows's ``die`` entry."""
    if request.param == "no-lock-file":
        return SetupLockSource(tmp_path / "no-such-lock.yaml")
    return write_lock(tmp_path / "setup-tools.lock.yaml", {"die": {"windows-x64": ("4.0.0", _URL, "0" * 64)}})


def test_linux_records_the_diec_on_path_when_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_source: SetupLockSource, capsys: pytest.CaptureFixture[str]
) -> None:
    """FTL-014: the absolute path goes to ``tools.die``, replacing a hand-written value; ``diec --version`` is what ran; nothing is fetched."""
    upstream = FakeUpstream(monkeypatch)
    version = _Version(monkeypatch)
    diec = tmp_path / "bin" / "diec"
    monkeypatch.setattr(die_handler.shutil, "which", lambda name: str(diec) if name == "diec" else None)
    config_path = tmp_path / "tools.yaml"
    config_path.write_text(yaml.safe_dump({"tools": {"die": "/somewhere/else/diec"}}), encoding="utf-8")

    result = DieSetupHandler(SetupToolsSettings(), lock_source, platform="linux").install(tools_root=tmp_path / "tools", config_path=config_path)

    assert version.argvs == [[str(diec), "--version"]]
    assert result.installed_path == diec.as_posix()
    assert Path(result.installed_path).is_absolute()
    assert _tools(config_path)["die"] == diec.as_posix()
    assert upstream.requests == []
    assert "_SETUP_DIE_" not in capsys.readouterr().err
    assert not (tmp_path / "tools" / "die").exists()


def test_linux_without_diec_stops_and_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock_source: SetupLockSource) -> None:
    """FTL-014: ``E_SETUP_DIE_NOT_FOUND``, ``tools.die`` as it was (a hand-written value stays), nothing fetched, never ``E_SETUP_NOT_PINNED`` (ADR-0211)."""
    upstream = FakeUpstream(monkeypatch)
    version = _Version(monkeypatch)
    monkeypatch.setattr(die_handler.shutil, "which", lambda _name: None)
    config_path = tmp_path / "tools.yaml"
    config_path.write_text(yaml.safe_dump({"tools": {"die": "/by/hand/diec"}}), encoding="utf-8")

    for action in ("install", "update"):
        with pytest.raises(RuntimeError, match=r"^E_SETUP_DIE_NOT_FOUND") as raised:
            getattr(DieSetupHandler(SetupToolsSettings(), lock_source, platform="linux"), action)(
                tools_root=tmp_path / "tools", config_path=config_path
            )

        assert "https://github.com/horsicq/DIE-engine/releases" in str(raised.value)

    assert _tools(config_path)["die"] == "/by/hand/diec"
    assert upstream.requests == []
    assert version.argvs == []
    assert not (tmp_path / "tools").exists()


@pytest.mark.parametrize(
    "version_kwargs",
    [
        pytest.param({"returncode": 127, "stderr": "error while loading shared libraries: libQt5Script.so.5"}, id="exit-code"),
        pytest.param({"error": OSError("[Errno 8] Exec format error: 'diec'")}, id="cannot-be-started"),
    ],
)
def test_linux_with_a_diec_that_does_not_run_stops_with_its_output_and_changes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lock_source: SetupLockSource,
    version_kwargs: dict[str, object],
) -> None:
    """FTL-014: ``E_SETUP_DIE_NOT_RUNNABLE`` carries the head of what ``diec --version`` printed (or why it could not start) and the package to install; ``tools.die`` is not written."""
    _Version(monkeypatch, **version_kwargs)  # type: ignore[arg-type]
    monkeypatch.setattr(die_handler.shutil, "which", lambda _name: str(tmp_path / "diec"))
    config_path = tmp_path / "tools.yaml"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIE_NOT_RUNNABLE") as raised:
        DieSetupHandler(SetupToolsSettings(), lock_source, platform="linux").install(tools_root=tmp_path / "tools", config_path=config_path)

    message = str(raised.value)
    assert ("libQt5Script.so.5" in message) or ("Exec format error" in message)
    assert "libqt5script5" in message
    assert not config_path.exists() or "die" not in _tools(config_path)


def test_the_plan_on_linux_names_the_path_search_and_never_the_pin(lock_source: SetupLockSource) -> None:
    """The dry-run step and the pin report: nothing is fetched, nothing is pinned."""
    handler = DieSetupHandler(SetupToolsSettings(), lock_source, platform="linux")

    plan = handler.plan_install()

    assert "PATH" in plan.summary
    assert plan.pinned is None
    assert handler.pinned_records() is None
    assert "Not pinned" not in plan.summary
