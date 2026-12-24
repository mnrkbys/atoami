# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools`` for Node.js and CyberChef (docs/design/11-entrypoints.md「CyberChefの導入」, ADR-0183, docs/design/14-quality-and-ops.md CCF-011 and CCF-013).

The network and the processes the handler starts are replaced here: a served Node.js archive stands for nodejs.org, and one function stands
for node, npm, the crypto-api fix and the launch check, so the order, the arguments and what is left behind on a failure can be read.
What Node.js really does under a memory limit needs the installed one and is the last section (skipped without it).
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.tool_setup import resolve
from atoami.tool_setup.handlers import cyberchef as cyberchef_module
from atoami.tool_setup.handlers.cyberchef import RUNNER_SCRIPT, CyberchefSetupHandler
from atoami.tool_setup.settings import SetupToolsSettings
from tests import cyberchef_support
from tests.setup_lock_support import FakeUpstream, write_lock

if TYPE_CHECKING:
    from collections.abc import Callable

    from tests.loader_support import FakeLoader

NODE_VERSION = "26.13.1"
CYBERCHEF_VERSION = "11.6.0"
_URL = f"https://example.invalid/node-v{NODE_VERSION}-linux-x64.tar.xz"
_WINDOWS_URL = f"https://example.invalid/node-v{NODE_VERSION}-win-x64.zip"
_TOP = f"node-v{NODE_VERSION}-linux-x64"


def _node_archive() -> bytes:
    """A ``node-v<version>-linux-x64.tar.xz`` laid out as nodejs.org's: ``bin/node`` and npm under ``lib/node_modules``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as archive:
        for name in (f"{_TOP}/bin/node", f"{_TOP}/lib/node_modules/npm/bin/npm-cli.js"):
            data = name.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _windows_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in (f"node-v{NODE_VERSION}-win-x64/node.exe", f"node-v{NODE_VERSION}-win-x64/node_modules/npm/bin/npm-cli.js"):
            archive.writestr(name, name.encode())
    return buffer.getvalue()


def _package_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "package"
    directory.mkdir()
    (directory / "package.json").write_text(json.dumps({"dependencies": {"cyberchef": CYBERCHEF_VERSION, "terser": "^5.51.2"}}), encoding="utf-8")
    (directory / "package-lock.json").write_text("{}", encoding="utf-8")
    return directory


def _tools(config_path: Path) -> dict[str, str]:
    return yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"] if config_path.exists() else {}


class _Steps:
    """What node, npm, the crypto-api fix and the launch check do, as one replacement for ``CyberchefSetupHandler._run``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, npm_error: str | None = None, launch: str | None = None, with_fix: bool = True) -> None:
        self.calls: list[dict[str, Any]] = []
        #: What the live installation (``tools_root``) held at the moment npm ran, to show nothing is published before the checks pass.
        self.live_during_npm: list[str] = []
        self.live: list[Path] = []
        self.npm_error, self.with_fix = npm_error, with_fix
        self.launch = f"cyberchef {CYBERCHEF_VERSION}\n" if launch is None else launch
        monkeypatch.setattr(CyberchefSetupHandler, "_run", staticmethod(self._run))
        monkeypatch.setattr(cyberchef_module, "prepare_linux_executable", lambda *_args, **_kwargs: None)

    def _run(self, command: list[str], *, cwd: Path | None, env: dict[str, str] | None, failure: str, classify: bool = False) -> str:
        self.calls.append({"command": command, "cwd": cwd, "env": env, "failure": failure, "classify": classify})
        if command[1:] == ["--version"]:
            return f"v{NODE_VERSION}\n"
        if command[1].endswith("npm-cli.js"):
            self.live_during_npm = [path.read_text(encoding="utf-8") for path in self.live if path.is_file()]
            cache = Path(command[command.index("--cache") + 1])
            (cache / "_cacache").mkdir(parents=True)  # npm writes its cache here: it must be inside what is cleaned up afterwards
            if self.npm_error is not None:
                raise RuntimeError(self.npm_error)
            assert cwd is not None
            package = cwd / "node_modules" / "cyberchef"
            (package / "src" / "core" / "config" / "scripts").mkdir(parents=True)
            if self.with_fix:
                (package / "src" / "core" / "config" / "scripts" / "fixCryptoApiImports.mjs").write_text("// fix", encoding="utf-8")
            return ""
        if command[-1].endswith("fixCryptoApiImports.mjs"):
            return ""
        if str(RUNNER_SCRIPT) in command:
            return self.launch
        raise AssertionError(command)

    def names(self) -> list[str]:
        """Which step each call was: node, npm, fix, launch."""
        return [self._kind(call["command"]) for call in self.calls]

    @staticmethod
    def _kind(command: list[str]) -> str:
        if command[1:] == ["--version"]:
            return "node"
        if command[1].endswith("npm-cli.js"):
            return "npm"
        return "launch" if str(RUNNER_SCRIPT) in command else "fix"


def _handler(tmp_path: Path, source: Any, **kwargs: Any) -> CyberchefSetupHandler:  # noqa: ANN401 -- the handler's keyword arguments
    return CyberchefSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64", package_dir=_package_dir(tmp_path), **kwargs)


def _served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401 -- the lock source
    upstream = FakeUpstream(monkeypatch)
    digest = upstream.serve(_URL, _node_archive())
    return write_lock(tmp_path / "setup-tools.lock.yaml", {"cyberchef": {"linux-x86_64": (NODE_VERSION, _URL, digest)}}), upstream


# --- CCF-011: a successful install ---------------------------------------------------------------------------------------------


def test_install_verifies_node_unpacks_it_runs_npm_ci_and_records_both_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011."""
    source, upstream = _served(tmp_path, monkeypatch)
    steps = _Steps(monkeypatch)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    result = _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    node_dir, cyberchef_dir = tools_root / "node" / NODE_VERSION, tools_root / "cyberchef" / CYBERCHEF_VERSION
    assert upstream.requests == [_URL]
    assert (node_dir / "bin" / "node").is_file()
    assert sorted(path.name for path in cyberchef_dir.iterdir() if path.is_file()) == ["package-lock.json", "package.json"]
    assert _tools(config_path) == {"node": (node_dir / "bin" / "node").as_posix(), "cyberchef": cyberchef_dir.as_posix()}
    assert (result.installed_path, result.details) == (cyberchef_dir.as_posix(), f"node={NODE_VERSION};cyberchef={CYBERCHEF_VERSION}")
    assert [artifact.name for artifact in result.artifacts] == ["linux-x86_64"]
    assert steps.names() == ["node", "npm", "fix", "launch"]
    assert not [path for path in tools_root.rglob("*") if ".staging" in path.name or ".backup" in path.name]


def test_npm_runs_with_the_installed_node_first_on_path_and_without_install_scripts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: ``npm`` starts with ``#!/usr/bin/env node``, so the installed Node.js's ``bin`` leads ``PATH``; no package script runs, grunt included."""
    source, _ = _served(tmp_path, monkeypatch)
    steps = _Steps(monkeypatch)
    tools_root = tmp_path / "tools"

    _handler(tmp_path, source).install(tools_root=tools_root, config_path=tmp_path / "tools.yaml")

    npm = next(call for call in steps.calls if call["command"][1].endswith("npm-cli.js"))
    first = Path(npm["env"]["PATH"].split(os.pathsep)[0])
    # CyberChef is built with the staged Node.js, before anything is published (11章「失敗は既存の配置を壊さない」).
    assert first.name == "bin"
    assert first.parent.parent == tools_root / "node"
    assert first.parent.name.endswith(".staging")
    assert Path(npm["command"][0]) == first / "node"
    assert npm["command"][2:5] == ["ci", "--omit=dev", "--ignore-scripts"]
    assert npm["classify"] is True
    assert npm["cwd"].parent == tools_root / "cyberchef"  # the staging directory beside the final one
    scripts = [part for call in steps.calls for part in call["command"] if part.endswith(".mjs")]
    assert [Path(script).name for script in scripts] == ["fixCryptoApiImports.mjs", "cyberchef_runner.mjs"]
    assert not any("grunt" in part or "SnackBar" in part for call in steps.calls for part in call["command"])


def test_the_launch_check_runs_the_bundled_script_in_the_staged_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011."""
    source, _ = _served(tmp_path, monkeypatch)
    steps = _Steps(monkeypatch)
    tools_root = tmp_path / "tools"

    _handler(tmp_path, source).install(tools_root=tools_root, config_path=tmp_path / "tools.yaml")

    launch = next(call["command"] for call in steps.calls if str(RUNNER_SCRIPT) in call["command"])
    assert launch[-2] == "--version"
    assert Path(launch[-1]).parent == tools_root / "cyberchef"
    assert Path(launch[-1]) != tools_root / "cyberchef" / CYBERCHEF_VERSION  # checked before it is published
    assert RUNNER_SCRIPT.is_file()


# --- CCF-011: failures leave the installation and the records as they were -------------------------------------------------------


def _with_previous(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """An earlier installation of the same versions, recorded in ``tools.yaml``."""
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"
    node_dir, cyberchef_dir = tools_root / "node" / NODE_VERSION, tools_root / "cyberchef" / CYBERCHEF_VERSION
    (node_dir / "bin").mkdir(parents=True)
    (node_dir / "bin" / "node").write_text("previous node", encoding="utf-8")
    cyberchef_dir.mkdir(parents=True)
    (cyberchef_dir / "marker").write_text("previous cyberchef", encoding="utf-8")
    records = {"node": (node_dir / "bin" / "node").as_posix(), "cyberchef": cyberchef_dir.as_posix()}
    config_path.write_text(yaml.safe_dump({"tools": records}), encoding="utf-8")
    return tools_root, config_path, records


def _unchanged(tools_root: Path, config_path: Path, records: dict[str, str]) -> None:
    assert (tools_root / "node" / NODE_VERSION / "bin" / "node").read_text(encoding="utf-8") == "previous node"
    assert (tools_root / "cyberchef" / CYBERCHEF_VERSION / "marker").read_text(encoding="utf-8") == "previous cyberchef"
    assert sorted(path.name for path in (tools_root / "cyberchef").iterdir()) == [CYBERCHEF_VERSION]
    assert sorted(path.name for path in (tools_root / "node").iterdir()) == [NODE_VERSION]
    assert _tools(config_path) == records


def test_a_node_archive_that_does_not_match_the_lock_is_refused_and_nothing_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: ``E_SETUP_DIGEST_MISMATCH`` before anything is unpacked or run."""
    upstream = FakeUpstream(monkeypatch)
    upstream.serve(_URL, _node_archive() + b"tampered")
    pinned = "0" * 64
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"cyberchef": {"linux-x86_64": (NODE_VERSION, _URL, pinned)}})
    steps = _Steps(monkeypatch)
    tools_root, config_path, records = _with_previous(tmp_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH: cyberchef:"):
        _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    assert steps.calls == []
    _unchanged(tools_root, config_path, records)


def test_an_npm_integrity_failure_is_an_install_failure_and_rolls_node_back_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: a package whose hash is not the lock's makes ``npm ci`` fail (``E_SETUP_INSTALL_FAILED``); the Node.js already published is rolled back."""
    source, _ = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch, npm_error="E_SETUP_INSTALL_FAILED: npm ci failed: npm error code EINTEGRITY")
    tools_root, config_path, records = _with_previous(tmp_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: npm ci failed: .*EINTEGRITY"):
        _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    _unchanged(tools_root, config_path, records)


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("npm error code EINTEGRITY\nnpm error sha512-x integrity checksum failed", "E_SETUP_INSTALL_FAILED"),
        ("npm error code ENOTFOUND\nnpm error network request to https://registry.npmjs.org failed", "E_SETUP_DOWNLOAD_FAILED"),
        ("npm error code ETIMEDOUT", "E_SETUP_DOWNLOAD_FAILED"),
        ("npm error something else", "E_SETUP_INSTALL_FAILED"),
    ],
)
def test_the_code_of_a_failed_npm_follows_what_failed(stderr: str, code: str) -> None:
    """CCF-011: integrity and other failures are install failures; a registry that cannot be reached is a failed download (11章)."""
    script = f"import sys; sys.stderr.write({stderr!r}); sys.exit(1)"

    with pytest.raises(RuntimeError, match=f"^{code}: ") as caught:
        CyberchefSetupHandler._run([sys.executable, "-c", script], cwd=None, env=None, failure="E_SETUP_INSTALL_FAILED: npm ci failed", classify=True)  # noqa: SLF001

    assert stderr.splitlines()[0] in str(caught.value)


def test_a_launch_check_that_fails_keeps_the_installation_and_the_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011."""
    source, _ = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch, launch="cyberchef 11.4.0\n")
    tools_root, config_path, records = _with_previous(tmp_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: the launch check printed 'cyberchef 11.4.0'"):
        _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    _unchanged(tools_root, config_path, records)


def test_a_cyberchef_without_the_import_fix_script_cannot_be_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: the fix is what makes the Node API load; a package that does not carry it fails the install instead of leaving a broken one."""
    source, _ = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch, with_fix=False)
    tools_root, config_path, records = _with_previous(tmp_path)

    with pytest.raises(
        RuntimeError,
        match=rf"^E_SETUP_INSTALL_FAILED: cyberchef {re.escape(CYBERCHEF_VERSION)} does not contain node_modules/cyberchef/src/core/config/scripts/fixCryptoApiImports.mjs",
    ):
        _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    _unchanged(tools_root, config_path, records)


def test_a_first_installation_that_fails_leaves_nothing_and_records_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011."""
    source, _ = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch, npm_error="E_SETUP_INSTALL_FAILED: npm ci failed: boom")
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    with pytest.raises(RuntimeError, match="npm ci failed"):
        _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    assert not config_path.exists()
    assert [path for path in tools_root.rglob("*") if path.is_file()] == []


def test_the_package_files_are_part_of_the_repository_and_pin_an_exact_cyberchef(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: missing files, no ``cyberchef`` dependency and a range instead of a version are refused before anything is fetched."""
    source, upstream = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch)
    directory = _package_dir(tmp_path)
    handler = CyberchefSetupHandler(SetupToolsSettings(), source, platform="linux", machine="x86_64", package_dir=directory)
    (directory / "package.json").write_text(json.dumps({"dependencies": {"cyberchef": "^11.5.0"}}), encoding="utf-8")

    with pytest.raises(RuntimeError, match="must pin cyberchef to an exact version"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")
    (directory / "package.json").write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="does not pin cyberchef"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")
    (directory / "package-lock.json").unlink()
    with pytest.raises(RuntimeError, match="package-lock.json is missing"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert upstream.requests == []


# --- platforms -----------------------------------------------------------------------------------------------------------------


def test_windows_takes_the_zip_and_records_node_exe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = FakeUpstream(monkeypatch)
    digest = upstream.serve(_WINDOWS_URL, _windows_archive())
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"cyberchef": {"windows-x64": (NODE_VERSION, _WINDOWS_URL, digest)}})
    steps = _Steps(monkeypatch)
    tools_root, config_path = tmp_path / "tools", tmp_path / "tools.yaml"

    result = CyberchefSetupHandler(SetupToolsSettings(), source, platform="win32", machine="AMD64", package_dir=_package_dir(tmp_path)).install(
        tools_root=tools_root, config_path=config_path
    )

    node = tools_root / "node" / NODE_VERSION / "node.exe"
    assert node.is_file()
    assert _tools(config_path)["node"] == node.as_posix()
    assert [artifact.name for artifact in result.artifacts] == ["windows-x64"]
    npm = next(call["command"] for call in steps.calls if call["command"][1].endswith("npm-cli.js"))
    staged = Path(npm[0]).parent
    assert staged.parent == tools_root / "node"  # the staged Node.js: nothing is published yet
    assert staged.name.endswith(".staging")
    assert Path(npm[1]) == staged / "node_modules" / "npm" / "bin" / "npm-cli.js"


@pytest.mark.parametrize(
    ("platform", "machine", "available"),
    [("linux", "x86_64", True), ("linux", "aarch64", True), ("win32", None, True), ("linux", "riscv64", False), ("darwin", "arm64", False)],
)
def test_only_the_projects_hosts_can_install_it_and_the_lock_is_not_read_first(
    tmp_path: Path, platform: str, machine: str | None, available: bool
) -> None:
    """CCF-011 (11章「実行環境による制約」): a refused host fails before the lock is read or anything fetched."""
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {})
    handler = CyberchefSetupHandler(SetupToolsSettings(), source, platform=platform, machine=machine, package_dir=_package_dir(tmp_path))

    assert (handler.unavailable_reason() is None) is available
    if not available:
        with pytest.raises(RuntimeError, match="^E_SETUP_NOT_IMPLEMENTED: cyberchef"):
            handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


def test_a_host_the_lock_has_no_entry_for_is_not_pinned(tmp_path: Path) -> None:
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {})

    with pytest.raises(RuntimeError, match="^E_SETUP_NOT_PINNED: .*cyberchef"):
        _handler(tmp_path, source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


# --- pin: Node.js only -------------------------------------------------------------------------------------------------------


def _index(monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, object]], sums: str) -> None:
    monkeypatch.setattr(resolve, "fetch_json_value", lambda _url: entries)
    monkeypatch.setattr(resolve, "fetch_text", lambda _url: sums)


_FILES = ["linux-arm64", "linux-x64", "win-x64-zip"]
_SUMS = "".join(
    f"{digit * 64}  node-v26.13.1-{suffix}\n" for digit, suffix in (("a", "linux-arm64.tar.xz"), ("b", "linux-x64.tar.xz"), ("c", "win-x64.zip"))
)


def test_pin_takes_the_newest_lts_of_the_major_with_the_digests_nodejs_publishes(monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: a pre-release of the next major and a non-LTS release are skipped; the SHA-256 is from ``SHASUMS256.txt``."""
    _index(
        monkeypatch,
        [
            {"version": "v27.0.0-alpha.1", "lts": False, "files": _FILES},
            {"version": "v26.14.0", "lts": False, "files": _FILES},
            {"version": "v26.13.1", "lts": "Lithium", "files": _FILES},
            {"version": "v24.22.3", "lts": "Krypton", "files": _FILES},
        ],
        _SUMS,
    )

    candidates = resolve.resolve_cyberchef("https://nodejs.org/dist", 26)

    assert [(c.key, c.version, c.url, c.published_sha256) for c in candidates] == [
        ("windows-x64", "26.13.1", "https://nodejs.org/dist/v26.13.1/node-v26.13.1-win-x64.zip", "c" * 64),
        ("linux-x86_64", "26.13.1", "https://nodejs.org/dist/v26.13.1/node-v26.13.1-linux-x64.tar.xz", "b" * 64),
        ("linux-aarch64", "26.13.1", "https://nodejs.org/dist/v26.13.1/node-v26.13.1-linux-arm64.tar.xz", "a" * 64),
    ]


@pytest.mark.parametrize(
    ("entries", "sums", "message"),
    [
        ([{"version": "v26.14.0", "lts": False, "files": _FILES}], _SUMS, "no LTS Node.js release of version 26"),
        ([{"version": "v26.13.1", "lts": "Lithium", "files": ["linux-x64", "win-x64-zip"]}], _SUMS, "has no node-v26.13.1-linux-arm64.tar.xz"),
        ([{"version": "v26.13.1", "lts": "Lithium", "files": _FILES}], _SUMS.splitlines(keepends=True)[0], "has no node-v26.13.1-win-x64.zip"),
    ],
)
def test_pin_stops_when_nodejs_does_not_offer_what_the_lock_needs(
    monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, object]], sums: str, message: str
) -> None:
    """CCF-011: ``E_SETUP_DOWNLOAD_FAILED`` rather than a lock that lacks an environment."""
    _index(monkeypatch, entries, sums)

    with pytest.raises(RuntimeError, match=f"^E_SETUP_DOWNLOAD_FAILED: .*{message}"):
        resolve.resolve_cyberchef("https://nodejs.org/dist/", 26)


# --- CCF-013: the memory limit, with the configured Node.js (skipped without it) ----------------------------------------------------


requires_node = pytest.mark.skipif(
    cyberchef_support.installed() is None or sys.platform != "linux",
    reason="Node.js and CyberChef are not installed (setup-tools install --tool cyberchef); Linux only",
)
MIB = 1024 * 1024


def _under_limit(node: Path, limit_mib: int, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``node`` with ``RLIMIT_DATA`` set to ``limit_mib`` and the V8 heap to half of it, as the worker will (ADR-0183)."""

    import resource  # noqa: PLC0415 -- POSIX only; the callers are Linux only

    def limit() -> None:
        resource.setrlimit(resource.RLIMIT_DATA, (limit_mib * MIB, limit_mib * MIB))

    return subprocess.run(  # noqa: S603 -- argv list, shell=False
        [str(node), f"--max-old-space-size={limit_mib // 2}", "--no-warnings", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        preexec_fn=limit,  # noqa: PLW1509 -- the limit must be set in the child, before node starts
        timeout=300,
        check=False,
    )


@requires_node
def test_node_and_the_launch_script_start_under_the_floor_limit() -> None:
    """CCF-013 (a): at the smallest ``max_memory_mb`` the config allows (1024), Node.js starts and the launch check passes."""
    node, cyberchef = cyberchef_support.installed()  # type: ignore[misc]

    completed = _under_limit(node, 1024, str(RUNNER_SCRIPT), "--version", str(cyberchef))

    pinned = json.loads(Path("config/cyberchef/package.json").read_text(encoding="utf-8"))["dependencies"][
        "cyberchef"
    ]  # the installed one is the pin
    assert (completed.returncode, completed.stdout.strip()) == (0, f"cyberchef {pinned}")


@requires_node
@pytest.mark.parametrize(
    "script",
    [
        "const b = Buffer.alloc(3 * 1024 * 1024 * 1024, 1); console.log('ALLOCATED', b.length)",
        "const b = new Uint8Array(3 * 1024 * 1024 * 1024); b.fill(1); console.log('ALLOCATED', b.length)",
    ],
)
def test_an_allocation_past_the_limit_fails_instead_of_succeeding(script: str) -> None:
    """CCF-013 (b): a Buffer or ArrayBuffer larger than the limit is an allocation error (exit 1, a RangeError), never a success."""
    node, _ = cyberchef_support.installed()  # type: ignore[misc]

    completed = _under_limit(node, 1024, "-e", script)

    assert completed.returncode != 0
    assert "ALLOCATED" not in completed.stdout


@requires_node
def test_a_gunzip_that_expands_past_the_limit_dies_instead_of_expanding(tmp_path: Path) -> None:
    """CCF-013 (b): CyberChef's own Gunzip on an input that expands to more than the limit does not produce the output."""
    import zlib  # noqa: PLC0415

    node, cyberchef = cyberchef_support.installed()  # type: ignore[misc]
    compressor = zlib.compressobj(1, zlib.DEFLATED, 31)
    chunk = bytes(MIB)
    bomb = tmp_path / "bomb.gz"
    with bomb.open("wb") as handle:
        for _ in range(2048):  # 2 GiB of zeros, a few MB compressed
            handle.write(compressor.compress(chunk))
        handle.write(compressor.flush())
    script = tmp_path / "bomb.mjs"
    script.write_text(
        "import { pathToFileURL } from 'node:url'; import path from 'node:path'; import fs from 'node:fs';\n"
        f"const chef = (await import(pathToFileURL(path.join({str(cyberchef)!r}, 'node_modules/cyberchef/src/node/index.mjs')).href)).default;\n"
        f"const out = await chef.bake(fs.readFileSync({str(bomb)!r}), [{{ op: 'Gunzip', args: [] }}]);\n"
        "console.log('EXPANDED', out.value.byteLength);\n",
        encoding="utf-8",
    )

    completed = _under_limit(node, 1024, str(script), cwd=tmp_path)

    assert "EXPANDED" not in completed.stdout


def test_a_relative_tools_root_still_gives_the_steps_absolute_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011: the default ``tools_root`` is ``tools``; the steps run with the staging directory as their working directory, so a relative
    path to node would not resolve there. What is recorded stays relative, like the other tools'."""
    source, _ = _served(tmp_path, monkeypatch)
    steps = _Steps(monkeypatch)
    handler = _handler(tmp_path, source)
    monkeypatch.chdir(tmp_path)

    handler.install(tools_root=Path("tools"), config_path=Path("tools.yaml"))

    for call in steps.calls:
        assert Path(call["command"][0]).is_absolute(), call["command"]
        assert call["cwd"] is None or call["cwd"].is_absolute()
    assert _tools(tmp_path / "tools.yaml") == {"node": f"tools/node/{NODE_VERSION}/bin/node", "cyberchef": f"tools/cyberchef/{CYBERCHEF_VERSION}"}


# --- reviewer findings: cleanup, publication order, the Windows architecture ---------------------------------------------------


def _leftovers(temp_root: Path) -> list[Path]:
    return sorted(temp_root.glob("atoami-cyberchef-*"))


@pytest.mark.parametrize("failing", [False, True])
def test_npms_cache_is_removed_with_the_temporary_directory_whether_the_install_works_or_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: bool
) -> None:
    """CCF-011: the cache npm fills (about 80 MiB) lives in the temporary directory, which outlives every step that uses it."""
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp_root))
    monkeypatch.setattr("tempfile.tempdir", None)
    source, _ = _served(tmp_path, monkeypatch)
    steps = _Steps(monkeypatch, npm_error="E_SETUP_INSTALL_FAILED: npm ci failed: boom" if failing else None)
    handler = _handler(tmp_path, source)

    if failing:
        with pytest.raises(RuntimeError, match="npm ci failed"):
            handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")
    else:
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert steps.names().count("npm") == 1
    assert _leftovers(temp_root) == []


def test_the_temporary_directory_is_removed_after_the_records_and_its_removal_cannot_fail_the_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CCF-011: ``tools.yaml`` is written before the temporary directory goes, and a directory that cannot be removed is not an error
    (``ignore_cleanup_errors``), since the install has already been recorded."""
    source, _ = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch)
    seen: dict[str, Any] = {}
    real = cyberchef_module.tempfile.TemporaryDirectory

    class Spy(real):  # type: ignore[valid-type, misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401 -- the standard library's signature
            seen["kwargs"] = kwargs
            super().__init__(*args, **kwargs)

        def cleanup(self) -> None:
            seen["recorded_before_cleanup"] = (tmp_path / "tools.yaml").is_file()
            super().cleanup()

    monkeypatch.setattr(cyberchef_module.tempfile, "TemporaryDirectory", Spy)

    _handler(tmp_path, source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert seen["kwargs"]["ignore_cleanup_errors"] is True
    assert seen["recorded_before_cleanup"] is True


def test_nothing_is_published_until_node_and_cyberchef_both_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CCF-011 (11章「失敗は既存の配置を壊さない」): while npm and the launch check run, the live Node.js and CyberChef are the earlier ones."""
    source, _ = _served(tmp_path, monkeypatch)
    steps = _Steps(monkeypatch)
    tools_root, config_path, _records = _with_previous(tmp_path)
    steps.live = [tools_root / "node" / NODE_VERSION / "bin" / "node", tools_root / "cyberchef" / CYBERCHEF_VERSION / "marker"]

    _handler(tmp_path, source).install(tools_root=tools_root, config_path=config_path)

    assert steps.live_during_npm == ["previous node", "previous cyberchef"]
    assert (tools_root / "node" / NODE_VERSION / "bin" / "node").read_text(encoding="utf-8") == "node-v26.13.1-linux-x64/bin/node"


def _group(tmp_path: Path, *, previous: bool) -> tuple[Path, Path]:
    first, second = tmp_path / "a" / "1", tmp_path / "b" / "1"
    if previous:
        for path, text in ((first, "old a"), (second, "old b")):
            path.mkdir(parents=True)
            (path / "x").write_text(text, encoding="utf-8")
    return first, second


def _write(path: Path, text: str) -> None:
    (path / "x").write_text(text, encoding="utf-8")


def _text(path: Path) -> str:
    return (path / "x").read_text(encoding="utf-8")


def _publish_both(first: Path, second: Path, *, commit: Callable[[], None] | None = None, fail: str | None = None) -> None:
    """Fill both staging trees, then fail the block (``fail``), or register ``commit`` and let the block end."""
    from atoami.tool_setup._publish import staged_publications  # noqa: PLC0415

    with staged_publications(first, second) as group:
        _write(group.paths[0], "new a")
        _write(group.paths[1], "new b")
        if fail is not None:
            raise RuntimeError(fail)
        group.commit = commit


@pytest.mark.parametrize("previous", [True, False])
def test_published_together_a_failing_commit_puts_every_target_back(tmp_path: Path, previous: bool) -> None:
    """The group is one unit: both trees are in place before the commit runs, and a commit that fails undoes both."""
    first, second = _group(tmp_path, previous=previous)
    inside: list[str] = []

    def commit() -> None:
        inside.extend([_text(first), _text(second)])
        message = "recording failed"
        raise OSError(message)

    with pytest.raises(OSError, match="recording failed"):
        _publish_both(first, second, commit=commit)

    assert inside == ["new a", "new b"]
    if previous:
        assert [_text(first), _text(second)] == ["old a", "old b"]
    else:
        assert not first.exists()
        assert not second.exists()
    leftovers = [path.name for parent in (first.parent, second.parent) for path in parent.iterdir()]
    assert leftovers == (["1", "1"] if previous else [])


def test_published_together_a_failing_second_swap_restores_the_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from atoami.tool_setup import _publish  # noqa: PLC0415

    first, second = _group(tmp_path, previous=True)
    real = _publish.replace_with_retry
    calls = {"count": 0}

    def flaky(source: Path, destination: Path) -> None:
        calls["count"] += 1
        if calls["count"] == 4 and destination == second:  # second target: old moved aside (3), new moved in (4)
            message = "cannot rename"
            raise OSError(message)
        real(source, destination)

    monkeypatch.setattr(_publish, "replace_with_retry", flaky)

    with pytest.raises(OSError, match="cannot rename"):
        _publish_both(first, second)

    assert [_text(first), _text(second)] == ["old a", "old b"]


def test_published_together_a_staging_tree_that_cannot_be_made_leaves_none_behind(tmp_path: Path) -> None:
    """The second target's parent is a regular file, so its staging tree cannot be made; the first one's is removed again."""
    first, _ = _group(tmp_path, previous=True)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a directory", encoding="utf-8")

    with pytest.raises(OSError, match=r"."):
        _publish_both(first, blocked / "1")

    assert _text(first) == "old a"
    assert [path.name for path in first.parent.iterdir()] == ["1"]  # no staging directory left beside the live one


def test_published_together_a_block_that_fails_publishes_nothing(tmp_path: Path) -> None:
    first, second = _group(tmp_path, previous=True)

    with pytest.raises(RuntimeError, match="checks failed"):
        _publish_both(first, second, fail="checks failed")

    assert [_text(first), _text(second)] == ["old a", "old b"]


@pytest.mark.parametrize("machine", ["ARM64", "x86", "arm64", "i386"])
def test_windows_is_x64_only_for_this_tool(tmp_path: Path, machine: str) -> None:
    """CCF-011 (11章「実行環境による制約」): the other Windows architectures are refused before the lock is read or anything fetched,
    though the shared platform policy does not look at the Windows architecture."""
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {})
    handler = CyberchefSetupHandler(SetupToolsSettings(), source, platform="win32", machine=machine, package_dir=_package_dir(tmp_path))

    assert handler.unavailable_reason() == f"E_SETUP_NOT_IMPLEMENTED: cyberchef install on Windows supports x64 only, not {machine!r}"
    with pytest.raises(RuntimeError, match="^E_SETUP_NOT_IMPLEMENTED: cyberchef install on Windows supports x64 only"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")
    assert handler.plan_install().summary.startswith("Cannot be installed on this host: E_SETUP_NOT_IMPLEMENTED")


@pytest.mark.parametrize("machine", ["AMD64", "amd64", "x86_64"])
def test_windows_x64_is_installable(tmp_path: Path, machine: str) -> None:
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {})
    handler = CyberchefSetupHandler(SetupToolsSettings(), source, platform="win32", machine=machine, package_dir=_package_dir(tmp_path))

    assert handler.unavailable_reason() is None
    assert handler.lock_keys() == ["windows-x64"]


# --- CCF-015: the OS library the lock's Node.js loads (ADR-0210) ---------------------------------------------------------------


def test_linux_x86_64_without_libatomic_is_stopped_before_anything_is_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader
) -> None:
    source, upstream = _served(tmp_path, monkeypatch)
    loader.missing = {"libatomic.so.1"}

    with pytest.raises(RuntimeError, match=r"^E_SETUP_LIBATOMIC_NOT_FOUND") as raised:
        _handler(tmp_path, source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert "libatomic1" in str(raised.value)
    assert upstream.requests == []
    assert not (tmp_path / "tools").exists()


def test_linux_x86_64_with_libatomic_loads_that_soname_and_installs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader) -> None:
    source, _ = _served(tmp_path, monkeypatch)
    _Steps(monkeypatch)

    _handler(tmp_path, source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert loader.loaded[:1] == ["libatomic.so.1"]


@pytest.mark.parametrize(("platform", "machine"), [("linux", "aarch64"), ("win32", "AMD64")])
def test_aarch64_and_windows_do_not_look_for_libatomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader, platform: str, machine: str
) -> None:
    source, _ = _served(tmp_path, monkeypatch)
    loader.missing = {"libatomic.so.1"}
    handler = CyberchefSetupHandler(SetupToolsSettings(), source, platform=platform, machine=machine, package_dir=_package_dir(tmp_path))

    assert handler.os_requirement_problems() == []
    assert loader.loaded == []
