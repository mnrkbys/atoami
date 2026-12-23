# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools`` removes a tool's older version directories after a successful install.

docs/design/11-entrypoints.md「古い版の削除」, ADR-0258, docs/design/14-quality-and-ops.md STL-076 to STL-079. Nothing is downloaded or
started: the network and every launch are stand-ins.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

import pytest
import yaml

from atoami.config import save_tool_path
from atoami.tool_setup.handlers.die import DieSetupHandler
from atoami.tool_setup.orchestrator import ToolSetupOrchestrator
from atoami.tool_setup.settings import SetupToolsSettings
from tests import test_setup_tools_cyberchef as cyberchef_tests
from tests import test_setup_tools_die as die_tests
from tests import test_setup_tools_sevenzip as sevenzip_tests
from tests.setup_lock_support import FakeUpstream, write_lock
from tests.test_setup_tools_lock import _LOCKED_TOOLS, _Spy

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.tool_setup.base import ToolSetupHandler
    from atoami.tool_setup.handlers.cyberchef import CyberchefSetupHandler
    from atoami.tool_setup.handlers.sevenzip import SevenZipSetupHandler

_OLDER = ("0.9", "0.9.5")
#: Creating a symbolic link on Windows needs a privilege the test run may not have.
_needs_symlinks = pytest.mark.skipif(os.name == "nt", reason="creating symbolic links needs a privilege on Windows")


def _old_versions(tool_dir: Path, *names: str) -> None:
    for name in names:
        (tool_dir / name).mkdir(parents=True)
        (tool_dir / name / "tool").write_text(name, encoding="utf-8")


def _names(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def _locked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> tuple[ToolSetupHandler, str, FakeUpstream]:
    """A handler for ``tool`` whose lock names one version, served and ready to install."""
    factory, key, url, wrap, version = _LOCKED_TOOLS[tool]
    upstream = FakeUpstream(monkeypatch)
    _Spy(monkeypatch)
    digest = upstream.serve(url, wrap(b"new"))
    return factory(write_lock(tmp_path / "setup-tools.lock.yaml", {tool: {key: (version, url, digest)}})), version, upstream


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize("tool", list(_LOCKED_TOOLS))
def test_only_the_installed_version_is_left_when_the_record_pointed_into_the_tool_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, action: str
) -> None:
    """STL-076: from a record on an older version, and again when the same version is installed once more."""
    handler, version, _ = _locked(tmp_path, monkeypatch, tool)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / tool, *_OLDER)
    save_tool_path(config_path, tool, tools_root / tool / "0.9.5" / "tool")

    getattr(handler, action)(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / tool) == [version]

    _old_versions(tools_root / tool, "0.1")
    getattr(handler, action)(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / tool) == [version]


@pytest.mark.parametrize(
    "record",
    [
        "none",
        "outside",
        "other-tools-root",
        "missing-new-version",
        "dot-dot",
        pytest.param("linked-version", marks=_needs_symlinks),
        pytest.param("link-inside-version", marks=_needs_symlinks),
    ],
)
def test_nothing_is_removed_unless_the_record_pointed_into_an_existing_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str) -> None:
    """STL-077: the record is judged as it was before publication."""
    handler, version, _ = _locked(tmp_path, monkeypatch, "rg")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "rg", *_OLDER)
    _old_versions(tmp_path / "elsewhere" / "rg", "0.8")
    if record == "linked-version":
        (tools_root / "rg" / "0.7").symlink_to(tmp_path / "elsewhere" / "rg" / "0.8", target_is_directory=True)
    if record == "link-inside-version":
        (tools_root / "rg" / "0.9" / "out").symlink_to(tmp_path / "elsewhere" / "rg" / "0.8", target_is_directory=True)
    recorded = {
        "outside": tmp_path / "bin" / "rg",
        "other-tools-root": tmp_path / "elsewhere" / "rg" / "0.8" / "tool",
        "missing-new-version": tools_root / "rg" / version / "rg.exe",
        "linked-version": tools_root / "rg" / "0.7" / "tool",
        "link-inside-version": tools_root / "rg" / "0.9" / "out" / "tool",
        "dot-dot": tools_root / "rg" / "0.9" / ".." / ".." / ".." / "elsewhere" / "rg" / "0.8" / "tool",
    }
    if record != "none":
        save_tool_path(config_path, "rg", recorded[record])
    before = _names(tools_root / "rg")

    handler.install(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "rg") == sorted([*before, version])
    assert _names(tmp_path / "elsewhere" / "rg") == ["0.8"]


@pytest.mark.parametrize("failure", ["download", "record"])
def test_a_run_that_fails_removes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """STL-077."""
    handler, _, upstream = _locked(tmp_path, monkeypatch, "rg")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "rg", *_OLDER)
    save_tool_path(config_path, "rg", tools_root / "rg" / "0.9" / "tool")
    if failure == "download":
        upstream.files.clear()
    else:

        def _refuse(*_args: object) -> None:
            msg = "the record could not be written"
            raise OSError(msg)

        monkeypatch.setattr("atoami.tool_setup.handlers.archive_tool.save_tool_path", _refuse)

    with pytest.raises((OSError, RuntimeError)):
        handler.install(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "rg") == sorted(_OLDER)


def test_links_junctions_files_and_other_names_stay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-077: a directory is removed for its name and type, whoever made it."""
    handler, version, _ = _locked(tmp_path, monkeypatch, "rg")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    tool_dir = tools_root / "rg"
    _old_versions(tool_dir, *_OLDER, "0.5", "v1.0", "7", "1.2.3-beta", ".0.9.0123.backup")
    _old_versions(tmp_path / "elsewhere", "kept")
    linked = ["1.1"] if os.name != "nt" else []
    if linked:
        (tool_dir / "1.1").symlink_to(tmp_path / "elsewhere" / "kept", target_is_directory=True)
    (tool_dir / "2.0").write_text("a file", encoding="utf-8")
    save_tool_path(config_path, "rg", tool_dir / "0.9" / "tool")
    isjunction = os.path.isjunction
    monkeypatch.setattr(os.path, "isjunction", lambda path: str(path).endswith(f"{os.sep}0.5") or isjunction(path))

    handler.install(tools_root=tools_root, config_path=config_path)

    assert _names(tool_dir) == sorted([version, "0.5", "v1.0", "7", "1.2.3-beta", ".0.9.0123.backup", *linked, "2.0"])
    assert _names(tmp_path / "elsewhere" / "kept") == ["tool"]


def test_a_version_that_cannot_be_removed_is_a_warning_and_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """STL-078."""
    handler, version, _ = _locked(tmp_path, monkeypatch, "rg")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "rg", *_OLDER)
    save_tool_path(config_path, "rg", tools_root / "rg" / "0.9" / "tool")
    rmtree = shutil.rmtree

    def _busy(path: Path, *args: object, **kwargs: object) -> None:
        if str(path).endswith(f"{os.sep}0.9"):
            msg = "in use"
            raise PermissionError(msg)
        rmtree(path, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "rmtree", _busy)
        handler.install(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "rg") == sorted(["0.9", version])
    assert "warning: could not remove the older version" in capsys.readouterr().err

    handler.install(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "rg") == [version]


def test_a_later_tool_that_fails_does_not_undo_the_removal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-079."""
    handler, version, _ = _locked(tmp_path, monkeypatch, "rg")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "rg", *_OLDER)
    save_tool_path(config_path, "rg", tools_root / "rg" / "0.9" / "tool")
    orchestrator = ToolSetupOrchestrator(SetupToolsSettings(), write_lock(tmp_path / "empty.lock.yaml", {}))
    orchestrator._handlers["rg"] = handler  # noqa: SLF001 -- the handler pinned for the test, in the orchestrator's order

    with pytest.raises(RuntimeError, match=r"^E_SETUP_"):
        orchestrator.execute("install", ["rg", "yara_x"], tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "rg") == [version]
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"]["rg"] == (tools_root / "rg" / version / "rg.exe").as_posix()


def test_7zip_removes_its_older_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-076."""
    handler: SevenZipSetupHandler = sevenzip_tests._linux(tmp_path, monkeypatch, sevenzip_tests._tar_xz("7zz", "License.txt"))  # noqa: SLF001
    sevenzip_tests._Host(monkeypatch)  # noqa: SLF001
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "sevenzip", "25.01")
    save_tool_path(config_path, "sevenzip", tools_root / "sevenzip" / "25.01" / "tool")

    handler.install(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "sevenzip") == ["26.06"]


def test_die_on_windows_removes_its_older_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-076."""
    upstream = FakeUpstream(monkeypatch)
    die_tests._Version(monkeypatch)  # noqa: SLF001
    url = die_tests._URL  # noqa: SLF001
    digest = upstream.serve(url, die_tests._zip("diec.exe"))  # noqa: SLF001
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"die": {"windows-x64": ("4.0.0", url, digest)}})
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "die", "3.10")
    save_tool_path(config_path, "die", tools_root / "die" / "3.10" / "tool")

    DieSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "die") == ["4.0.0"]


def test_cyberchef_removes_older_versions_of_both_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-076: ``node/`` is judged by ``tools.node``, ``cyberchef/`` by ``tools.cyberchef``."""
    source, _ = cyberchef_tests._served(tmp_path, monkeypatch)  # noqa: SLF001
    cyberchef_tests._Steps(monkeypatch)  # noqa: SLF001
    handler: CyberchefSetupHandler = cyberchef_tests._handler(tmp_path, source)  # noqa: SLF001
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    _old_versions(tools_root / "node", "24.0.0")
    _old_versions(tools_root / "cyberchef", "10.0.0")
    save_tool_path(config_path, "node", tools_root / "node" / "24.0.0" / "bin" / "node")

    handler.install(tools_root=tools_root, config_path=config_path)

    # tools.cyberchef had no record: its older version stays until the next install.
    assert _names(tools_root / "node") == [cyberchef_tests.NODE_VERSION]
    assert _names(tools_root / "cyberchef") == sorted(["10.0.0", cyberchef_tests.CYBERCHEF_VERSION])

    handler.update(tools_root=tools_root, config_path=config_path)

    assert _names(tools_root / "cyberchef") == [cyberchef_tests.CYBERCHEF_VERSION]


@pytest.mark.parametrize("action", ["plan_install", "plan_update"])
@pytest.mark.parametrize("tool", list(_LOCKED_TOOLS))
def test_the_plan_says_that_older_versions_are_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, action: str) -> None:
    """STL-077: and a plan removes nothing."""
    handler, _, _ = _locked(tmp_path, monkeypatch, tool)
    _old_versions(tmp_path / "tools" / tool, *_OLDER)

    summary = getattr(handler, action)().summary

    assert "Older versions are removed" in summary
    assert _names(tmp_path / "tools" / tool) == sorted(_OLDER)
