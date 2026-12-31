# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The setup-tools contract against its implementation (14.9節 STL-001..STL-006).

Matching command names proves nothing about the promises 11.1節 makes for this command:
which argument combinations it accepts, which error code a rejection carries, where a
tool lands, and what a failed run leaves behind. Each of those drifted independently of
the inventory, so each is checked here.

Nothing is downloaded: the fetch layer and subprocess launches are replaced.
"""

# ruff: noqa: S101

from __future__ import annotations

import io
import json
import os
import zipfile
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, get_args

import pytest
import yaml

from atoami import config as _config
from atoami.cli import main
from atoami.cli._common import format_error_text
from atoami.cli.setup_command import SUPPORTED_TOOLS
from atoami.tool_setup import _publish
from atoami.tool_setup._publish import recoverable_in_place, staged_publication
from atoami.tool_setup.base import ToolName, ToolSetupHandler
from atoami.tool_setup.handlers.evtx_dump import EvtxDumpSetupHandler
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.handlers.volatility3 import Volatility3SetupHandler
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.orchestrator import ToolSetupOrchestrator
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import DOWNLOAD_FILE, FakeUpstream, FakeUv, pinned_source, write_lock, write_requirements_file

if TYPE_CHECKING:
    from collections.abc import Callable

SETUP_CONFIG = str(Path("config/setup-tools.yaml"))


# ---------------------------------------------------------------------------
# STL-001 / STL-002 / STL-003: argument validation and the error contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subcommand", ["install", "update"])
@pytest.mark.parametrize(
    ("case", "selection"),
    [
        ("neither given", []),
        ("both given", ["--tool", "hayabusa", "--all"]),
    ],
)
def test_tool_and_all_are_mutually_exclusive_and_required(
    capsys: pytest.CaptureFixture[str],
    subcommand: str,
    case: str,
    selection: list[str],
) -> None:
    """STL-001: exactly one of --tool/--all, both directions refused with the code.

    `--tool hayabusa --all` used to exit 0 and install all five tools, so a run scoped
    to one tool silently did four more.
    """
    rc = main(["setup-tools", subcommand, "--setup-config", SETUP_CONFIG, "--dry-run", *selection])

    assert rc == 1, case
    assert "E_INPUT_INVALID" in capsys.readouterr().err, case


@pytest.mark.parametrize("subcommand", ["install", "update"])
def test_an_unsupported_tool_name_is_refused_with_the_contract_code(capsys: pytest.CaptureFixture[str], subcommand: str) -> None:
    """STL-002: argparse `choices` would exit 2 with a generic usage error instead."""
    rc = main(["setup-tools", subcommand, "--setup-config", SETUP_CONFIG, "--dry-run", "--tool", "hayabuza"])

    assert rc == 1
    stderr = capsys.readouterr().err
    assert "E_INPUT_INVALID" in stderr
    assert "hayabuza" in stderr


def test_the_supported_tool_set_and_order_match_the_contract() -> None:
    """STL-003: --all resolves to ToolName in the fixed order 11.1節 publishes."""
    assert get_args(ToolName) == SUPPORTED_TOOLS
    assert SUPPORTED_TOOLS == (
        "hayabusa",
        "evtx_dump",
        "pstrings",
        "rg",
        "juntei",
        "yara_x",
        "yara_forge",
        "capa",
        "floss",
        "die",
        "cyberchef",
        "eztools",
        "volatility3",
        "speakeasy",
        "memprocfs",
        "sevenzip",
        "tesseract",
    )
    assert ToolSetupOrchestrator(SetupToolsSettings()).supported_tools() == list(SUPPORTED_TOOLS)


# ---------------------------------------------------------------------------
# STL-004 / STL-005: versioned placement, and failure leaving it intact
# ---------------------------------------------------------------------------


def _zip_containing(path: Path, name: str, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, payload)


def _zip_bytes(name: str, payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, payload)
    return buffer.getvalue()


def _hayabusa_bytes(name: str, payload: bytes) -> bytes:
    """A Hayabusa archive: the executable and the profiles ``setup-tools`` adds its own to."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, payload)
        archive.writestr("config/profiles.yaml", "minimal:\n")
    return buffer.getvalue()


def _install_hayabusa(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, version: str, payload: bytes, fail: bool = False) -> SetupLockSource:
    """Serve (and pin) a Hayabusa Windows build; with ``fail``, the transfer itself fails."""
    source = pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "hayabusa",
        "windows-x64",
        version=version,
        url="https://example.invalid/hayabusa-win-x64.zip",
        payload=_hayabusa_bytes("hayabusa-win-x64.exe", payload),
    )
    if fail:

        def _failing_download(_url: str, _target_path: Path) -> None:
            msg = "E_SETUP_DOWNLOAD_FAILED: simulated transfer failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(DOWNLOAD_FILE, _failing_download)
    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(lambda _path: "skipped"))
    return source


def _install_evtx_dump(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, version: str, payload: bytes) -> SetupLockSource:
    return pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "evtx_dump",
        "windows-x64",
        version=version,
        url=f"https://example.invalid/evtx_dump-v{version}.exe",
        payload=payload,
    )


#: (tool key, handler, installer, expected leaf name for version 1.0.0)
_VERSIONED_TOOLS = [
    # The installers model Windows releases, so the handlers are pinned to Windows.
    ("hayabusa", partial(HayabusaSetupHandler, platform="win32"), _install_hayabusa, "hayabusa-win-x64.exe"),
    ("evtx_dump", partial(EvtxDumpSetupHandler, platform="win32"), _install_evtx_dump, "evtx_dump-v1.0.0.exe"),
]


@pytest.mark.parametrize(("tool_key", "handler_class", "installer", "leaf"), _VERSIONED_TOOLS)
def test_a_versioned_tool_lands_under_its_own_name_and_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool_key: str,
    handler_class: Callable[..., ToolSetupHandler],
    installer: Callable[..., SetupLockSource],
    leaf: str,
) -> None:
    """STL-004: `<tools_root>/<tool>/<version>/`, the directory named for the tool key.

    evtx_dump used `tools/evtx/`, so the tools.* key did not lead to its own directory.
    """
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    source = installer(monkeypatch, tmp_path, version="1.0.0", payload=b"first")

    result = handler_class(SetupToolsSettings(), source).install(tools_root=tools_root, config_path=config_path)

    expected = tools_root / tool_key / "1.0.0"
    assert expected.is_dir(), f"{tool_key} did not install under {expected}"
    assert Path(result.installed_path) == expected / leaf
    recorded = yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"][tool_key]
    assert Path(recorded) == expected / leaf


def test_a_failed_fetch_leaves_the_installed_version_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-005: the previous installation and its tools.* entry survive a failure.

    The handler used to rmtree the target before copying the new tree in, so a failure
    part-way through cost the operator the version they already had.
    """
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    source = _install_hayabusa(monkeypatch, tmp_path, version="1.0.0", payload=b"first")
    HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "hayabusa" / "1.0.0" / "hayabusa-win-x64.exe"
    before = installed.read_bytes()
    recorded_before = config_path.read_text(encoding="utf-8")

    # Same version, so publication targets the directory that already holds 1.0.0.
    source = _install_hayabusa(monkeypatch, tmp_path, version="1.0.0", payload=b"second", fail=True)
    with pytest.raises(RuntimeError, match="E_SETUP_DOWNLOAD_FAILED"):
        HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert installed.read_bytes() == before
    assert config_path.read_text(encoding="utf-8") == recorded_before
    leftovers = [path.name for path in (tools_root / "hayabusa").iterdir() if path.name != "1.0.0"]
    assert leftovers == [], f"working directories were left behind: {leftovers}"


def test_a_download_that_is_not_what_was_pinned_leaves_the_installed_evtx_dump_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-005: evtx_dump downloaded straight into the live path, with no staging."""
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    source = _install_evtx_dump(monkeypatch, tmp_path, version="1.0.0", payload=b"working-binary")
    EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)
    installed = tools_root / "evtx_dump" / "1.0.0" / "evtx_dump-v1.0.0.exe"

    # A truncated transfer is what a digest mismatch looks like on disk.
    upstream = FakeUpstream(monkeypatch)
    upstream.files["https://example.invalid/evtx_dump-v1.0.0.exe"] = b""
    with pytest.raises(RuntimeError, match="E_SETUP_DIGEST_MISMATCH"):
        EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert installed.read_bytes() == b"working-binary"


# ---------------------------------------------------------------------------
# STL-006: a self-managed root is restored when its installer fails (eztools: tests/test_setup_tools_eztools.py)
# ---------------------------------------------------------------------------


def test_a_failed_volatility3_sync_restores_the_previous_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-006: uv syncs into the live venv, so it is restored to its own path.

    A venv cannot be built elsewhere and moved -- it records its own absolute path --
    which is why the guard copies aside and restores rather than staging.
    """
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    venv_dir = tools_root / "volatility3" / "venv"
    uv = FakeUv(monkeypatch)
    handler = Volatility3SetupHandler(SetupToolsSettings(), write_requirements_file(tmp_path / "volatility3-requirements.txt"))

    handler.install(tools_root=tools_root, config_path=config_path)
    assert (venv_dir / "bin" / "vol").exists()
    config_before = config_path.read_text(encoding="utf-8")

    # The sync removes the entrypoint and then fails part-way.
    uv.sync_leaves = lambda target: (target / "bin" / "vol").unlink()
    uv.sync_error = "E_SETUP_INSTALL_FAILED: simulated sync failure"
    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        handler.update(tools_root=tools_root, config_path=config_path)

    # Restored to the same path, so the paths the venv baked into itself stay valid.
    assert (venv_dir / "bin" / "vol").read_text(encoding="utf-8") == "#!vol"
    assert (venv_dir / "pyvenv.cfg").read_text(encoding="utf-8") == f"home = {venv_dir}\n"
    assert config_path.read_text(encoding="utf-8") == config_before


# ---------------------------------------------------------------------------
# The publication mechanism itself (11.1節「冪等性と安全性」)
# ---------------------------------------------------------------------------


def test_staged_publication_swaps_only_after_the_block_succeeds(tmp_path: Path) -> None:
    target = tmp_path / "1.0.0"
    target.mkdir()
    (target / "tool.exe").write_text("old", encoding="utf-8")

    with staged_publication(target) as publication:
        (publication.path / "tool.exe").write_text("new", encoding="utf-8")
        # Not published yet: the previous installation is still what is on disk.
        assert (target / "tool.exe").read_text(encoding="utf-8") == "old"

    assert (target / "tool.exe").read_text(encoding="utf-8") == "new"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["1.0.0"]


def test_staged_publication_leaves_the_target_alone_when_the_block_raises(tmp_path: Path) -> None:
    """The order 15章 forbids -- delete the old tree, then place the new one -- is what
    cost the previous installation when the copy failed part-way through."""
    target = tmp_path / "1.0.0"
    target.mkdir()
    (target / "tool.exe").write_text("old", encoding="utf-8")

    def _fail_after_staging() -> None:
        with staged_publication(target) as publication:
            (publication.path / "tool.exe").write_text("new", encoding="utf-8")
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        _fail_after_staging()

    assert (target / "tool.exe").read_text(encoding="utf-8") == "old"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["1.0.0"]


def test_staged_publication_creates_a_first_installation(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "1.0.0"

    with staged_publication(target) as publication:
        (publication.path / "tool.exe").write_text("new", encoding="utf-8")

    assert (target / "tool.exe").read_text(encoding="utf-8") == "new"
    assert sorted(path.name for path in target.parent.iterdir()) == ["1.0.0"]


def test_recoverable_in_place_restores_the_root_to_its_own_path(tmp_path: Path) -> None:
    root = tmp_path / "venv"
    root.mkdir()
    (root / "pyvenv.cfg").write_text("home = original", encoding="utf-8")

    def _fail_after_mutating() -> None:
        with recoverable_in_place(root):
            (root / "pyvenv.cfg").write_text("home = half-updated", encoding="utf-8")
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        _fail_after_mutating()

    assert (root / "pyvenv.cfg").read_text(encoding="utf-8") == "home = original"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["venv"]


def test_recoverable_in_place_removes_a_root_that_did_not_exist_before(tmp_path: Path) -> None:
    """A first install that fails must not leave a partial tree behind."""
    root = tmp_path / "venv"

    def _fail_after_creating() -> None:
        with recoverable_in_place(root):
            root.mkdir()
            (root / "partial").write_text("x", encoding="utf-8")
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        _fail_after_creating()

    assert not root.exists()
    assert list(tmp_path.iterdir()) == []


def test_a_failed_first_install_removal_keeps_the_error_and_names_the_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-014: taking a first in-place installation away again can fail, and must be said.

    This path discarded the tree with ignore_errors and suppression, so a removal that
    could not finish left an installation on disk while the command reported only the
    original failure -- the one case chapter 11 promises to name. The staged publication
    already reported it; the self-managed one did not.
    """
    root = tmp_path / "venv"

    def _fail_to_remove(target: Path, **_kwargs: object) -> None:
        _ = target
        msg = "simulated rmtree failure"
        raise PermissionError(msg)

    def _fail_after_creating() -> None:
        with recoverable_in_place(root):
            root.mkdir()
            (root / "partial").write_text("x", encoding="utf-8")
            monkeypatch.setattr("atoami.tool_setup._publish.shutil.rmtree", _fail_to_remove)
            msg = "E_SETUP_INSTALL_FAILED: simulated install failure"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED") as raised:
        _fail_after_creating()

    assert "simulated rmtree failure" not in str(raised.value), "the cleanup failure replaced the install failure"
    assert root.exists(), "the tree that could not be removed is expected to remain"

    notes = "\n".join(getattr(raised.value, "__notes__", ()))
    assert str(root) in notes, "the operator is not told which installation was left behind"
    assert format_error_text(raised.value).endswith(notes)


def test_a_failed_first_install_removal_leaves_the_configuration_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-014 through a real self-managed handler: nothing is recorded for a tree that failed."""
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _config.save_tool_paths(config_path, {"hayabusa": Path("kept/hayabusa.exe")})
    config_before = config_path.read_bytes()

    venv_dir = tools_root / "volatility3" / "venv"
    uv = FakeUv(monkeypatch)
    handler = Volatility3SetupHandler(SetupToolsSettings(), write_requirements_file(tmp_path / "volatility3-requirements.txt"))

    def _fail_to_remove(target: Path, **_kwargs: object) -> None:
        _ = target
        msg = "simulated rmtree failure"
        raise PermissionError(msg)

    # From the moment the sync starts, removing a tree fails too: the run fails and cannot clean up after itself.
    uv.sync_leaves = lambda _venv: monkeypatch.setattr("atoami.tool_setup._publish.shutil.rmtree", _fail_to_remove)
    uv.sync_error = "E_SETUP_INSTALL_FAILED: simulated sync failure"

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED") as raised:
        handler.install(tools_root=tools_root, config_path=config_path)

    assert venv_dir.exists(), "the partial first install is expected to remain when it cannot be removed"
    assert str(venv_dir) in "\n".join(getattr(raised.value, "__notes__", ()))
    assert config_path.read_bytes() == config_before, "a tool that never installed must not be recorded"


# ---------------------------------------------------------------------------
# STL-007..STL-010: the commit boundary and the exceptional publication paths
# ---------------------------------------------------------------------------


def test_a_failed_publication_rename_leaves_the_previous_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-007: the swap itself can fail, and the old tree has to come back.

    Every earlier test fails while the target is still untouched, so none of them
    reaches the window where the old tree has already been moved aside.
    """
    target = tmp_path / "1.0.0"
    target.mkdir()
    (target / "tool.exe").write_text("old", encoding="utf-8")

    real_replace = _publish.replace_with_retry
    calls = {"n": 0}

    def _fail_second_rename(source: Path, destination: Path) -> None:
        calls["n"] += 1
        if calls["n"] == 2:  # target -> backup succeeded; staging -> target now fails
            msg = "simulated rename failure"
            raise OSError(msg)
        real_replace(source, destination)

    monkeypatch.setattr(_publish, "replace_with_retry", _fail_second_rename)

    def _publish_and_fail() -> None:
        with staged_publication(target) as publication:
            (publication.path / "tool.exe").write_text("new", encoding="utf-8")

    with pytest.raises(OSError, match="simulated rename failure"):
        _publish_and_fail()

    assert (target / "tool.exe").read_text(encoding="utf-8") == "old"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["1.0.0"]


def test_a_failed_restore_keeps_the_backup_and_reports_where_it_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-008: a rollback that cannot finish must not destroy the last copy.

    The helper used to suppress the restore error and then delete the backup
    unconditionally, turning a recoverable failure into a lost installation.
    """
    target = tmp_path / "1.0.0"
    target.mkdir()
    (target / "tool.exe").write_text("old", encoding="utf-8")

    real_replace = _publish.replace_with_retry
    calls = {"n": 0}

    def _fail_after_moving_the_target_aside(source: Path, destination: Path) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:  # the publish rename and then the restore rename
            msg = "simulated rename failure"
            raise OSError(msg)
        real_replace(source, destination)

    monkeypatch.setattr(_publish, "replace_with_retry", _fail_after_moving_the_target_aside)

    def _publish_and_fail() -> None:
        with staged_publication(target) as publication:
            (publication.path / "tool.exe").write_text("new", encoding="utf-8")

    with pytest.raises(OSError, match="simulated rename failure") as raised:
        _publish_and_fail()

    backups = [path for path in tmp_path.iterdir() if path.name.endswith(".backup")]
    assert len(backups) == 1, "the only remaining copy of the installation was deleted"
    assert (backups[0] / "tool.exe").read_text(encoding="utf-8") == "old"

    notes = "\n".join(getattr(raised.value, "__notes__", ()))
    assert backups[0].name in notes, "the operator is not told where the preserved copy is"
    assert format_error_text(raised.value).endswith(notes)


def test_a_failed_path_recording_rolls_the_installation_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-009: recording the path is the commit step, not a step after the commit.

    A failure here used to report the run as failed while leaving the newly published
    version in place, so the reported state and the installed state disagreed.
    """
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    source = _install_evtx_dump(monkeypatch, tmp_path, version="1.0.0", payload=b"working-binary")
    EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)
    installed = tools_root / "evtx_dump" / "1.0.0" / "evtx_dump-v1.0.0.exe"
    config_before = config_path.read_text(encoding="utf-8")

    source = _install_evtx_dump(monkeypatch, tmp_path, version="1.0.0", payload=b"newer-binary")

    def _refuse_to_record(*_args: object, **_kwargs: object) -> None:
        msg = "E_SETUP_INSTALL_FAILED: simulated tools.yaml write failure"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.tool_setup.handlers.evtx_dump.save_tool_path", _refuse_to_record)

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert installed.read_bytes() == b"working-binary"
    assert config_path.read_text(encoding="utf-8") == config_before


def test_a_failed_hayabusa_post_install_step_leaves_the_previous_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-010: update-rules runs before the boundary, so its failure is recoverable.

    It used to run after publication and after the config write, so a failed rule fetch
    reported failure while the new version was already installed and recorded.
    """
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    source = _install_hayabusa(monkeypatch, tmp_path, version="1.0.0", payload=b"first")
    HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)
    installed = tools_root / "hayabusa" / "1.0.0" / "hayabusa-win-x64.exe"
    config_before = config_path.read_text(encoding="utf-8")

    source = _install_hayabusa(monkeypatch, tmp_path, version="1.0.0", payload=b"second")

    def _failing_update_rules(_executable: Path) -> str:
        msg = "E_SETUP_INSTALL_FAILED: hayabusa update-rules failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(_failing_update_rules))

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert installed.read_bytes() == b"first"
    assert config_path.read_text(encoding="utf-8") == config_before


def test_a_failed_in_place_commit_restores_the_previous_tree(tmp_path: Path) -> None:
    """STL-009 for the self-managed roots: the commit step is inside the boundary."""
    root = tmp_path / "venv"
    root.mkdir()
    (root / "pyvenv.cfg").write_text("home = original", encoding="utf-8")

    def _mutate_then_fail_to_commit() -> None:
        with recoverable_in_place(root) as publication:
            (root / "pyvenv.cfg").write_text("home = updated", encoding="utf-8")

            def _refuse() -> None:
                msg = "boom"
                raise RuntimeError(msg)

            publication.commit = _refuse

    with pytest.raises(RuntimeError, match="boom"):
        _mutate_then_fail_to_commit()

    assert (root / "pyvenv.cfg").read_text(encoding="utf-8") == "home = original"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["venv"]


# ---------------------------------------------------------------------------
# STL-011 / STL-012: the commit boundary for a first install and a multi-key record
# ---------------------------------------------------------------------------


def test_a_failed_first_install_commit_leaves_no_placement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-011: with no previous version, rolling back means leaving nothing behind.

    The rollback only restored a predecessor, so a first installation whose commit
    failed stayed published while the command reported it had failed.
    """
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    config_path.write_text("tools:\n  hayabusa: kept/hayabusa.exe\n", encoding="utf-8")
    config_before = config_path.read_text(encoding="utf-8")

    source = _install_evtx_dump(monkeypatch, tmp_path, version="1.0.0", payload=b"first-ever")

    def _refuse_to_record(*_args: object, **_kwargs: object) -> None:
        msg = "E_SETUP_INSTALL_FAILED: simulated tools.yaml write failure"
        raise RuntimeError(msg)

    monkeypatch.setattr("atoami.tool_setup.handlers.evtx_dump.save_tool_path", _refuse_to_record)

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert not (tools_root / "evtx_dump" / "1.0.0").exists(), "a failed first install left its placement behind"
    assert list((tools_root / "evtx_dump").iterdir()) == [], "working directories were left behind"
    assert config_path.read_text(encoding="utf-8") == config_before
    assert [path.name for path in tmp_path.glob("tools.yaml.*")] == [], "a draft config file was left beside the real one"


def test_a_failed_group_write_leaves_no_key_and_no_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-012 at the writer itself: save_tool_paths is all-or-nothing.

    Held separately from the handler test so the boundary is pinned where it is
    implemented, rather than only through the one caller that records a group.
    """
    config_path = tmp_path / "tools.yaml"
    _config.save_tool_paths(config_path, {"lecmd": Path("tools/eztools/LECmd.exe")})
    config_before = config_path.read_bytes()

    def _fail_to_publish(_tmp_path: Path, _path: Path) -> None:
        msg = "simulated rename failure"
        raise OSError(msg)

    monkeypatch.setattr("atoami.config.replace_with_retry", _fail_to_publish)

    with pytest.raises(OSError, match="simulated rename failure"):
        _config.save_tool_paths(config_path, {"recmd": Path("tools/eztools/RECmd.exe"), "lecmd": Path("tools/eztools/LECmd.exe")})

    assert config_path.read_bytes() == config_before
    assert [path.name for path in tmp_path.glob("tools.yaml.*")] == []


def test_a_failed_draft_cleanup_keeps_the_original_error_and_names_the_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-013: removing the draft can fail, and must not become the reported failure.

    The cleanup ran unguarded, so a failing unlink escaped the except block: the operator
    was told about a deletion error instead of the reason the record failed, and the
    draft was left behind anyway with nothing naming it.
    """
    config_path = tmp_path / "tools.yaml"
    _config.save_tool_paths(config_path, {"lecmd": Path("tools/eztools/LECmd.exe")})
    config_before = config_path.read_bytes()

    def _fail_to_publish(_tmp_path: Path, _path: Path) -> None:
        msg = "E_CONFIG_FILE_INVALID: simulated rename failure"
        raise OSError(msg)

    def _fail_to_unlink(_self: Path, **_kwargs: object) -> None:
        msg = "simulated unlink failure"
        raise PermissionError(msg)

    monkeypatch.setattr("atoami.config.replace_with_retry", _fail_to_publish)
    monkeypatch.setattr(Path, "unlink", _fail_to_unlink)

    with pytest.raises(OSError, match="simulated rename failure") as raised:
        _config.save_tool_paths(config_path, {"recmd": Path("tools/eztools/RECmd.exe")})

    # The publication failure is what reaches the operator, not the cleanup failure.
    assert "simulated unlink failure" not in str(raised.value)

    drafts = list(tmp_path.glob("tools.yaml.*"))
    assert len(drafts) == 1, "the draft that could not be removed is expected to remain"
    notes = "\n".join(getattr(raised.value, "__notes__", ()))
    assert drafts[0].name in notes, "the operator is not told which file was left behind"
    assert "simulated unlink failure" in notes
    assert format_error_text(raised.value).endswith(notes)
    assert config_path.read_bytes() == config_before


# ---------------------------------------------------------------------------
# STL-020..STL-023: hayabusa and evtx_dump install the lock's artifact for this platform
# (11.1節「実行環境に応じた取得物（`hayabusa`・`evtx_dump`）」)
# ---------------------------------------------------------------------------

_ELF_BINARY = b"\x7fELF\x02\x01\x01" + bytes(57)
_SETUP_CONFIG_ARGS = ["--setup-config", SETUP_CONFIG]


def _linux_hayabusa(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, version: str, binary: bytes, machine_key: str = "linux-x86_64"
) -> tuple[list[list[str]], SetupLockSource]:
    """Pin a Hayabusa Linux build whose zip stores the binary as 0644, as the real one does."""
    name = f"hayabusa-{version}-lin-x64-gnu"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as bundle:
        info = zipfile.ZipInfo(name)
        info.external_attr = 0o100644 << 16
        bundle.writestr(info, binary)
        bundle.writestr("config/default_profile.yaml", "profile")
        bundle.writestr("config/profiles.yaml", "minimal:\n")
    source = pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "hayabusa",
        machine_key,
        version=version,
        url=f"https://example.invalid/{name}.zip",
        payload=buffer.getvalue(),
    )
    commands: list[list[str]] = []
    monkeypatch.setattr("atoami.tool_setup.handlers.hayabusa.run_setup_step", lambda command, **_kwargs: commands.append(list(command)))
    return commands, source


def _linux_evtx_dump(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, version: str, binary: bytes, start_fails: bool = False
) -> tuple[list[list[str]], SetupLockSource]:
    name = f"evtx_dump-v{version}-x86_64-unknown-linux-gnu"
    commands: list[list[str]] = []

    def _run_setup_step(command: list[str], **_kwargs: object) -> None:
        commands.append(list(command))
        if start_fails:
            msg = "E_SETUP_INSTALL_FAILED: evtx_dump did not start: version `GLIBC_2.99' not found"
            raise RuntimeError(msg)

    source = pinned_source(
        tmp_path,
        FakeUpstream(monkeypatch),
        "evtx_dump",
        "linux-x86_64",
        version=version,
        url=f"https://example.invalid/{name}",
        payload=binary,
    )
    monkeypatch.setattr("atoami.tool_setup.handlers.evtx_dump.run_setup_step", _run_setup_step)
    return commands, source


@pytest.mark.parametrize(("platform", "machine"), [("linux", "riscv64"), ("linux", "armv7l"), ("darwin", "arm64")])
@pytest.mark.parametrize("handler_class", [HayabusaSetupHandler, EvtxDumpSetupHandler])
def test_a_host_no_build_runs_on_is_refused_before_the_lock_is_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler_class: type[HayabusaSetupHandler | EvtxDumpSetupHandler],
    platform: str,
    machine: str,
) -> None:
    """STL-021: E_SETUP_NOT_IMPLEMENTED, not E_SETUP_NOT_PINNED, and nothing is fetched.

    The lock does not exist here, so a handler that read it first would have said so.
    """
    upstream = FakeUpstream(monkeypatch)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED"):
        handler_class(SetupToolsSettings(), SetupLockSource(tmp_path / "missing.lock.yaml"), platform=platform, machine=machine).install(
            tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml"
        )

    assert upstream.requests == []
    assert not (tmp_path / "tools").exists()


def test_linux_hayabusa_is_made_executable_and_started_by_update_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-022: zipfile restores no permission bits, and the archive stores the binary as 0644 anyway."""
    commands, source = _linux_hayabusa(monkeypatch, tmp_path, version="4.1.0", binary=_ELF_BINARY)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    HayabusaSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64").install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "hayabusa" / "4.1.0" / "hayabusa-4.1.0-lin-x64-gnu"
    if os.name != "nt":
        # Windows stores no execute bit; the record and the start-up check below still say what matters.
        assert installed.stat().st_mode & 0o111 == 0o111
    assert Path(yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"]["hayabusa"]) == installed
    # update-rules ran from the staging tree, on the binary that was then published.
    assert [Path(commands[0][0]).name, commands[0][1:]] == [installed.name, ["update-rules"]]


def test_linux_evtx_dump_is_made_executable_and_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-022: a single-file download has no execute bit; --version is the start-up check."""
    commands, source = _linux_evtx_dump(monkeypatch, tmp_path, version="0.12.3", binary=_ELF_BINARY)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64").install(tools_root=tools_root, config_path=config_path)

    installed = tools_root / "evtx_dump" / "0.12.3" / "evtx_dump-v0.12.3-x86_64-unknown-linux-gnu"
    if os.name != "nt":
        # Windows stores no execute bit; the record and the start-up check below still say what matters.
        assert installed.stat().st_mode & 0o111 == 0o111
    assert Path(yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"]["evtx_dump"]) == installed
    assert [Path(commands[0][0]).name, commands[0][1:]] == [installed.name, ["--version"]]


@pytest.mark.parametrize("tool", ["hayabusa", "evtx_dump"])
def test_a_linux_download_that_is_not_an_elf_leaves_the_previous_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """STL-022: installed once, then pinned to a non-ELF build; nothing is published or recorded."""
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    def _install(version: str, binary: bytes) -> None:
        if tool == "hayabusa":
            _commands, source = _linux_hayabusa(monkeypatch, tmp_path, version=version, binary=binary)
            HayabusaSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64").install(
                tools_root=tools_root, config_path=config_path
            )
        else:
            _commands, source = _linux_evtx_dump(monkeypatch, tmp_path, version=version, binary=binary)
            EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64").install(
                tools_root=tools_root, config_path=config_path
            )

    _install("1.0.0", _ELF_BINARY)
    config_before = config_path.read_bytes()

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: .* is not an ELF file"):
        _install("2.0.0", b"MZ\x90\x00 a Windows executable")

    assert config_path.read_bytes() == config_before
    assert sorted(path.name for path in (tools_root / tool).iterdir()) == ["1.0.0"]


def test_a_linux_evtx_dump_that_does_not_start_leaves_the_previous_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-023: a glibc older than the gnu build needs is caught at setup, inside the staging tree."""
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    _commands, source = _linux_evtx_dump(monkeypatch, tmp_path, version="0.12.3", binary=_ELF_BINARY)
    EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64").install(tools_root=tools_root, config_path=config_path)
    config_before = config_path.read_bytes()

    _commands, source = _linux_evtx_dump(monkeypatch, tmp_path, version="0.13.0", binary=_ELF_BINARY, start_fails=True)
    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: evtx_dump did not start"):
        EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64").install(tools_root=tools_root, config_path=config_path)

    assert config_path.read_bytes() == config_before
    assert sorted(path.name for path in (tools_root / "evtx_dump").iterdir()) == ["0.12.3"]


def _all_keys_lock(tmp_path: Path) -> SetupLockSource:
    """A lock pinning hayabusa and evtx_dump for every environment."""
    digest = "ab" * 32
    entries = {
        "hayabusa": {
            key: ("4.1.0", f"https://example.invalid/hayabusa-4.1.0-{key}.zip", digest) for key in ("windows-x64", "linux-x86_64", "linux-aarch64")
        },
        "evtx_dump": {
            key: ("0.12.3", f"https://example.invalid/evtx_dump-v0.12.3-{key}", digest) for key in ("windows-x64", "linux-x86_64", "linux-aarch64")
        },
    }
    return write_lock(tmp_path / "setup-tools.lock.yaml", entries)


@pytest.mark.parametrize(
    ("platform", "machine", "key"),
    [
        ("linux", "x86_64", "linux-x86_64"),
        ("linux", "aarch64", "linux-aarch64"),
        ("win32", "AMD64", "windows-x64"),
        # Windows keeps the x64 build whatever the architecture.
        ("win32", "ARM64", "windows-x64"),
    ],
)
def test_dry_run_reports_the_lock_entry_install_would_use(tmp_path: Path, platform: str, machine: str, key: str) -> None:
    """11.1節「出力」: the source stays the release page; the step names the pinned artifact for this host."""
    settings = SetupToolsSettings()
    source = _all_keys_lock(tmp_path)
    for handler, version, release_url in (
        (HayabusaSetupHandler(settings, source, platform=platform, machine=machine), "4.1.0", settings.hayabusa.release_url),
        (EvtxDumpSetupHandler(settings, source, platform=platform, machine=machine), "0.12.3", settings.evtx_dump.release_url),
    ):
        for step in (handler.plan_install(), handler.plan_update()):
            assert step.source == release_url
            assert step.pin_managed
            assert step.pinned is not None
            assert [record.name for record in step.pinned] == [key]
            assert f" {version} " in step.summary
            assert "ab" * 6 in step.summary


@pytest.mark.parametrize(("platform", "machine"), [("linux", "riscv64"), ("darwin", "arm64")])
def test_dry_run_of_a_host_install_refuses_names_that_and_pins_nothing(tmp_path: Path, platform: str, machine: str) -> None:
    """A host install refuses is reported as such, not as a plan for another platform (STL-025)."""
    settings = SetupToolsSettings()
    source = _all_keys_lock(tmp_path)
    for handler in (
        HayabusaSetupHandler(settings, source, platform=platform, machine=machine),
        EvtxDumpSetupHandler(settings, source, platform=platform, machine=machine),
    ):
        for step in (handler.plan_install(), handler.plan_update()):
            assert step.summary.startswith("Cannot be installed on this host: E_SETUP_NOT_IMPLEMENTED")
            assert step.pinned is None


# STL-025: tools a host cannot install
# ---------------------------------------------------------------------------


def _on_platform(monkeypatch: pytest.MonkeyPatch, platform: str, machine: str | None = None) -> None:
    monkeypatch.setattr("sys.platform", platform)
    if machine is not None:
        # setup_target reads platform.machine() through the module it imports it by; a Windows host
        # answers "" there, which would read as an unsupported architecture under a faked sys.platform.
        monkeypatch.setattr("atoami.tool_setup._platform._platform.machine", lambda: machine)


def _fail_on_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any download fail the test."""

    def _fetch(*_args: object, **_kwargs: object) -> None:
        pytest.fail("something was fetched although the platform is refused")

    monkeypatch.setattr(DOWNLOAD_FILE, _fetch)


@pytest.mark.parametrize(("platform", "machine", "unavailable"), [("linux", "x86_64", {}), ("win32", None, {})])
def test_list_names_the_tools_this_host_cannot_install(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    platform: str,
    machine: str | None,
    unavailable: dict[str, str],
) -> None:
    """STL-025: by the same check as install, with install's own message; nothing fetched."""
    _on_platform(monkeypatch, platform, machine)
    _fail_on_fetch(monkeypatch)

    rc = main(["setup-tools", "list", *_SETUP_CONFIG_ARGS])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["unavailable"] == unavailable
    # What the command supports, and where each tool comes from, do not depend on the host.
    assert payload["supported_tools"] == list(SUPPORTED_TOOLS)


@pytest.mark.parametrize(
    ("platform", "machine", "unavailable"),
    [
        (
            "darwin",
            "arm64",
            {
                "eztools",
                "evtx_dump",
                "hayabusa",
                "pstrings",
                "rg",
                "juntei",
                "yara_x",
                "capa",
                "floss",
                "die",
                "cyberchef",
                "memprocfs",
                "sevenzip",
                "tesseract",
            },
        ),
        # eztools, hayabusa, evtx_dump, pstrings, rg, yara_x and capa are installed for x86_64 and aarch64 alike.
        (
            "linux",
            "riscv64",
            {
                "eztools",
                "evtx_dump",
                "hayabusa",
                "pstrings",
                "rg",
                "juntei",
                "yara_x",
                "capa",
                "floss",
                "cyberchef",
                "memprocfs",
                "sevenzip",
                "tesseract",
            },
        ),
        # FTL-013: upstream publishes no FLOSS for Linux aarch64. MPF-011: nor does `memprocfs` publish a wheel for it. SZP-014: 7-Zip is set up on x64 only.
        ("linux", "aarch64", {"floss", "memprocfs", "sevenzip", "tesseract"}),
    ],
)
def test_list_names_every_tool_this_host_cannot_install(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    platform: str,
    machine: str,
    unavailable: set[str],
) -> None:
    """STL-025 for every handler: unavailable carries install's own E_SETUP_NOT_IMPLEMENTED message."""
    _on_platform(monkeypatch, platform)
    monkeypatch.setattr("atoami.tool_setup._platform._platform.machine", lambda: machine)
    _fail_on_fetch(monkeypatch)

    rc = main(["setup-tools", "list", *_SETUP_CONFIG_ARGS])

    assert rc == 0
    listed = json.loads(capsys.readouterr().out)["unavailable"]
    assert set(listed) == unavailable
    assert all(message.startswith("E_SETUP_NOT_IMPLEMENTED: ") for message in listed.values())
