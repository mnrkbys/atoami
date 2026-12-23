# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``setup-tools`` for YARA Forge's rule packages (docs/design/14-quality-and-ops.md 14.56 YRS-015, YRS-019 to YRS-022, ADR-0225).

Nothing is downloaded: ``_Upstream`` answers ``urlopen`` with the release metadata and the three zips, and ``yr`` is a small
executable stub that rejects a rule file holding the word ``BROKEN``.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

from atoami.runners.files import yara_rule_sets
from atoami.runners.files.yara_rule_sets import FORGE_PACKAGES
from atoami.tool_setup.handlers.yara_forge import YaraForgeSetupHandler
from atoami.tool_setup.lock import SetupLockSource, load_setup_lock
from atoami.tool_setup.orchestrator import ToolSetupOrchestrator
from atoami.tool_setup.pin import PINNABLE_TOOLS
from atoami.tool_setup.settings import SetupToolsSettings
from atoami.tool_setup.update_rules import execute_update_rules, plan_update_rules
from tests.setup_lock_support import sha256_of, write_lock

if TYPE_CHECKING:
    from urllib.request import Request

    from atoami.tool_setup.base import ExecutionResult

TAG = "20261115"
API = "https://api.github.com/repos/YARAHQ/yara-forge/releases/latest"
URL = "https://example.invalid/{tag}/yara-forge-rules-{package}.zip"


def _zip(package: str, *, rules: str | None = None, members: dict[str, str] | None = None) -> bytes:
    """A package's zip as upstream lays it out: the rule file under ``packages/<package>/`` beside files that are not placed."""
    buffer = io.BytesIO()
    body = f"rule forge_{package} {{ condition: true }}\n" if rules is None else rules
    with zipfile.ZipFile(buffer, mode="w") as bundle:
        bundle.writestr(f"packages/{package}/yara-rules-{package}.yar", body)
        bundle.writestr(f"packages/{package}/yara-rules-{package}.md", "release notes")
        bundle.writestr("README.md", "readme")
        for name, content in (members or {}).items():
            bundle.writestr(name, content)
    return buffer.getvalue()


def _empty_zip() -> bytes:
    """A package without its rule file."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as bundle:
        bundle.writestr("README.md", "no rules here")
    return buffer.getvalue()


class _Upstream:
    """GitHub in memory, at ``urlopen``: the "latest release" API and the zips it names. A release of ``TAG`` is up from the start."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.served: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.authorized: list[str] = []
        monkeypatch.setattr("atoami.tool_setup._download.urlopen", self._open)
        self.publish(tag=TAG)

    def publish(
        self,
        *,
        tag: str,
        zips: dict[str, bytes] | None = None,
        missing: str | None = None,
        no_digest: str | None = None,
        replaced: str | None = None,
        api_down: bool = False,
        name: str | None = None,
        digest: str | None = None,
    ) -> None:
        """Make ``tag`` the latest release; the keyword arguments break one thing about it (``digest``: what follows ``sha256:``)."""
        assets = []
        for package in FORGE_PACKAGES:
            url = URL.format(tag=tag, package=package)
            self.served[url] = (zips or {}).get(package) or _zip(package)
            published = sha256_of(self.served[url]) if digest is None else digest
            asset = {"name": f"yara-forge-rules-{package}.zip", "browser_download_url": url, "digest": f"sha256:{published}"}
            if package == no_digest:
                del asset["digest"]
            if package == replaced:
                self.served[url] = _zip(package, rules="rule replaced { condition: true }\n")
            if package != missing:
                assets.append(asset)
        self.served[API] = json.dumps({"tag_name": tag, "name": name, "assets": assets}).encode()
        if api_down:
            del self.served[API]

    def _open(self, request: Request, timeout: float) -> io.BytesIO:  # noqa: ARG002 -- urlopen's signature
        url = request.full_url
        self.requests.append(url)
        if request.has_header("Authorization"):
            self.authorized.append(url)
        if url not in self.served:
            msg = "connection refused"
            raise OSError(msg)
        return io.BytesIO(self.served[url])


def _fake_yr(tmp_path: Path) -> tuple[Path, Path]:
    """An executable that records each compile it is given and exits 1 for a rule file that holds ``BROKEN``."""
    log = tmp_path / "yr-runs.txt"
    script = tmp_path / "fake-yr.py"
    script.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"open({str(log)!r}, 'a').write(sys.argv[-1] + '\\n')\n"
        "if 'BROKEN' in open(sys.argv[-1], encoding='utf-8').read():\n"
        "    sys.stderr.write('error: syntax error\\n')\n"
        "    raise SystemExit(1)\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        launcher = tmp_path / "fake-yr.bat"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "%~dpn0.py" %*\r\n', encoding="utf-8")
        return launcher, log
    script.chmod(0o755)
    return script, log


def _handler() -> YaraForgeSetupHandler:
    return YaraForgeSetupHandler(SetupToolsSettings())


def _tools_yaml(tmp_path: Path, **tools: object) -> Path:
    path = tmp_path / "tools.yaml"
    path.write_text(yaml.safe_dump({"tools": tools}), encoding="utf-8")
    return path


def _recorded(path: Path) -> dict[str, str]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["tools"]


# --- install and update ------------------------------------------------------------------------------------------------


def _install(tmp_path: Path, config: Path, *, action: str = "install", root: str = "tools") -> ExecutionResult:
    return getattr(_handler(), action)(tools_root=tmp_path / root, config_path=config)


def _releases(tmp_path: Path, root: str = "tools") -> list[str]:
    return sorted(path.name for path in (tmp_path / root / "yara_forge").iterdir())


@pytest.mark.parametrize("action", ["install", "update"])
def test_the_latest_release_is_placed_under_its_tag_and_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    """YRS-015: no lock is read; ``packages/<p>/yara-rules-<p>.yar`` of each zip, and nothing else of the zip, go under ``yara_forge/<tag>/``."""
    upstream = _Upstream(monkeypatch)
    yr, log = _fake_yr(tmp_path)
    config = _tools_yaml(tmp_path, yara_x=str(yr))

    result = _install(tmp_path, config, action=action)

    target = tmp_path / "tools" / "yara_forge" / TAG
    assert sorted(path.name for path in target.iterdir()) == [f"yara-rules-{package}.yar" for package in sorted(FORGE_PACKAGES)]
    assert yara_rule_sets.forge_rule_file(target, "full").read_text(encoding="utf-8") == "rule forge_full { condition: true }\n"
    assert _recorded(config)["yara_forge"] == target.as_posix()
    assert _recorded(config)["yara_x"] == str(yr)
    assert (result.tool, result.action, result.installed_path, result.details) == ("yara_forge", action, target.as_posix(), f"version_after={TAG}")
    assert [(record.name, record.version) for record in result.artifacts] == [(package, TAG) for package in FORGE_PACKAGES]
    assert [record.sha256 for record in result.artifacts] == [sha256_of(upstream.served[URL.format(tag=TAG, package=p)]) for p in FORGE_PACKAGES]
    assert [Path(line).name for line in log.read_text(encoding="utf-8").splitlines()] == [f"yara-rules-{package}.yar" for package in FORGE_PACKAGES]
    assert upstream.requests == [API, *(URL.format(tag=TAG, package=package) for package in FORGE_PACKAGES)]


def test_only_the_api_request_carries_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-019: the token goes to ``api.github.com`` and not with a package's download."""
    monkeypatch.setenv("ATOAMI_GITHUB_TOKEN", "fake-token")
    upstream = _Upstream(monkeypatch)

    _install(tmp_path, _tools_yaml(tmp_path))

    assert upstream.authorized == [API]


@pytest.mark.parametrize(
    ("broken", "code", "message"),
    [
        ({"tag": "v5.0"}, "E_SETUP_DOWNLOAD_FAILED", "not an eight-digit date"),
        ({"tag": "v20261201"}, "E_SETUP_DOWNLOAD_FAILED", "not an eight-digit date"),
        ({"tag": "", "name": "20261201"}, "E_SETUP_DOWNLOAD_FAILED", "not an eight-digit date"),
        ({"digest": ""}, "E_SETUP_DOWNLOAD_FAILED", "no usable sha256 digest"),
        ({"digest": "abc"}, "E_SETUP_DOWNLOAD_FAILED", "no usable sha256 digest"),
        ({"missing": "full"}, "E_SETUP_DOWNLOAD_FAILED", "yara-forge-rules-full.zip"),
        ({"no_digest": "extended"}, "E_SETUP_DOWNLOAD_FAILED", "no usable sha256 digest"),
        ({"replaced": "full"}, "E_SETUP_DIGEST_MISMATCH", "release's digest"),
        ({"api_down": True}, "E_SETUP_DOWNLOAD_FAILED", "releases/latest"),
    ],
)
def test_a_release_that_cannot_be_taken_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: dict[str, object], code: str, message: str
) -> None:
    """YRS-019: nothing is placed, recorded or removed, and nothing is unpacked; a mismatch gives no advice to pin."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir()
    recorded = config.read_bytes()
    unpacked: list[object] = []
    monkeypatch.setattr("atoami.tool_setup.handlers.yara_forge.extract_zip_checked", lambda *args: unpacked.append(args))
    upstream.publish(**{"tag": "20261201", **broken})

    with pytest.raises(RuntimeError, match=f"{code}.*{message}") as caught:
        _install(tmp_path, config, action="update")

    assert "setup-tools pin" not in str(caught.value)
    assert unpacked == []
    if code == "E_SETUP_DOWNLOAD_FAILED":
        assert upstream.requests[-1] == API  # invalid metadata fetches no package
    assert config.read_bytes() == recorded
    assert _releases(tmp_path) == ["20260101", TAG]


@pytest.mark.parametrize("failure", ["compile", "missing_rule_file", "record"])
def test_a_release_that_cannot_be_published_removes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """YRS-015, YRS-021: a failed compile, a zip without its rule file or a failed record leaves the placement, the record and older releases."""
    upstream = _Upstream(monkeypatch)
    yr, _log = _fake_yr(tmp_path)
    config = _tools_yaml(tmp_path, yara_x=str(yr))
    _install(tmp_path, config)
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir()
    kept = {path.name: path.read_bytes() for path in (tmp_path / "tools" / "yara_forge" / TAG).iterdir()}
    recorded = config.read_bytes()
    rules = {"compile": {"extended": _zip("extended", rules="rule b { BROKEN }\n")}, "missing_rule_file": {"extended": _empty_zip()}}
    upstream.publish(tag="20261201", zips=rules.get(failure))
    if failure == "record":

        def _refuse(*_args: object) -> None:
            msg = "E_SETUP_INSTALL_FAILED: the record cannot be written"
            raise RuntimeError(msg)

        monkeypatch.setattr("atoami.tool_setup.handlers.yara_forge.save_tool_path", _refuse)

    with pytest.raises(RuntimeError, match="E_SETUP_INSTALL_FAILED"):
        _install(tmp_path, config, action="update")

    assert _releases(tmp_path) == ["20260101", TAG]
    assert {path.name: path.read_bytes() for path in (tmp_path / "tools" / "yara_forge" / TAG).iterdir()} == kept
    assert config.read_bytes() == recorded


def test_without_tools_yara_x_nothing_is_compiled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-015: no ``tools.yara_x`` means no check, even for a rule file no ``yr`` would take."""
    _Upstream(monkeypatch).publish(tag=TAG, zips={"core": _zip("core", rules="rule b { BROKEN }\n")})
    config = _tools_yaml(tmp_path)

    result = _install(tmp_path, config)

    assert (tmp_path / "tools" / "yara_forge" / TAG / "yara-rules-core.yar").read_text(encoding="utf-8") == "rule b { BROKEN }\n"
    assert _recorded(config)["yara_forge"] == result.installed_path


# --- the same release ----------------------------------------------------------------------------------------------------


def test_the_installed_latest_release_is_not_fetched_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-020: only the API is asked, ``yr`` does not run, and the record and the other releases stay."""
    upstream = _Upstream(monkeypatch)
    yr, log = _fake_yr(tmp_path)
    config = _tools_yaml(tmp_path, yara_x=str(yr))
    _install(tmp_path, config)
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir()
    recorded = config.read_bytes()
    log.unlink()
    upstream.requests.clear()

    result = _install(tmp_path, config, action="update")

    assert upstream.requests == [API]
    assert not log.exists()
    assert (result.details, result.artifacts) == (f"version_before={TAG};version_after={TAG}", [])
    assert result.installed_path == _recorded(config)["yara_forge"]
    assert config.read_bytes() == recorded
    assert _releases(tmp_path) == ["20260101", TAG]


def test_a_release_that_lost_a_rule_file_is_placed_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-020: the same tag is fetched again, and nothing is removed because the record did not move."""
    _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir()
    lost = tmp_path / "tools" / "yara_forge" / TAG / "yara-rules-core.yar"
    lost.unlink()

    result = _install(tmp_path, config, action="update")

    assert lost.is_file()
    assert [record.name for record in result.artifacts] == list(FORGE_PACKAGES)
    assert _releases(tmp_path) == ["20260101", TAG]


# --- the releases that are kept ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("previous", ["20260301", "20271231"])
def test_the_new_release_and_the_one_before_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, previous: str) -> None:
    """YRS-021: whatever the order of the names, the others that are shaped like a tag go; anything else stays, links included."""
    upstream = _Upstream(monkeypatch)
    upstream.publish(tag=previous)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    root = tmp_path / "tools" / "yara_forge"
    for name in ("20260101", "20260201", "notes", "2026010", "202601011"):
        (root / name).mkdir()
    (root / "20260401").write_text("a file", encoding="utf-8")
    kept = ["202601011", "2026010", "20260401", "notes"]
    if os.name != "nt":
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "precious").write_text("x", encoding="utf-8")
        (root / "20260501").symlink_to(outside, target_is_directory=True)
        kept.append("20260501")
    upstream.publish(tag="20261201")

    result = _install(tmp_path, config, action="update")

    assert result.details == f"version_before={previous};version_after=20261201"
    assert _releases(tmp_path) == sorted([*kept, previous, "20261201"])
    if os.name != "nt":
        assert (tmp_path / "outside" / "precious").is_file()


@pytest.mark.parametrize("record", ["none", "another_root"])
def test_nothing_is_removed_without_a_release_before_under_the_same_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: str) -> None:
    """YRS-021: a first placement, or one beside a record that points to another ``yara_forge/``, removes nothing."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    if record == "another_root":
        _install(tmp_path, config, root="elsewhere")
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir(parents=True)
    upstream.publish(tag="20261201")

    _install(tmp_path, config)

    assert _releases(tmp_path) == ["20260101", "20261201"]


def test_a_release_that_cannot_be_removed_is_left_with_a_warning_until_a_later_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """YRS-021: the run succeeds; the next replacement removes what was left."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    stuck = tmp_path / "tools" / "yara_forge" / "20260101"
    stuck.mkdir()
    real_rmtree = shutil.rmtree

    def _rmtree(path: object, *args: object, **kwargs: object) -> None:
        if Path(str(path)) == stuck:
            msg = "in use"
            raise PermissionError(msg)
        real_rmtree(path, *args, **kwargs)  # type: ignore[arg-type]

    upstream.publish(tag="20261201")
    with monkeypatch.context() as patched:
        patched.setattr("atoami.tool_setup.handlers.yara_forge.shutil.rmtree", _rmtree)
        result = _install(tmp_path, config, action="update")

    assert result.status == "success"
    assert _releases(tmp_path) == ["20260101", TAG, "20261201"]
    assert "could not remove the older release" in capsys.readouterr().err

    upstream.publish(tag="20261202")
    _install(tmp_path, config, action="update")

    assert _releases(tmp_path) == ["20261201", "20261202"]


@pytest.mark.skipif(os.name == "nt", reason="making a symbolic link needs a privilege on Windows")
@pytest.mark.parametrize("leads_to", ["latest", "outside"])
def test_a_record_that_is_a_link_is_not_a_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leads_to: str) -> None:
    """YRS-020 to YRS-022: a tag-shaped link is neither the installed release nor the one before, and ``update-rules`` refuses it."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    root = tmp_path / "tools" / "yara_forge"
    (root / "20260101").mkdir()
    elsewhere = tmp_path / "outside"
    elsewhere.mkdir()
    alias = root / "20260201"
    alias.symlink_to(root / TAG if leads_to == "latest" else elsewhere, target_is_directory=True)
    config.write_text(yaml.safe_dump({"tools": {"yara_forge": alias.as_posix()}}), encoding="utf-8")

    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        _update_rules(config)
    if leads_to == "outside":
        upstream.publish(tag="20261201")
    result = _install(tmp_path, config, action="update")

    latest = TAG if leads_to == "latest" else "20261201"
    assert [record.name for record in result.artifacts] == list(FORGE_PACKAGES)
    assert _recorded(config)["yara_forge"] == (root / latest).as_posix()
    assert _releases(tmp_path) == sorted({"20260101", "20260201", TAG, latest})


def test_a_relative_record_under_a_linked_root_is_the_installed_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-020: links above the release and a relative record do not stop it being recognized."""
    upstream = _Upstream(monkeypatch)
    real = tmp_path / "store"
    real.mkdir()
    (tmp_path / "tools").mkdir()
    if os.name != "nt":
        (tmp_path / "tools" / "yara_forge").symlink_to(real, target_is_directory=True)
    config = _tools_yaml(tmp_path)
    monkeypatch.chdir(tmp_path)
    _handler().install(tools_root=Path("tools"), config_path=config)
    upstream.requests.clear()

    result = _handler().update(tools_root=tmp_path / "tools", config_path=config)

    assert upstream.requests == [API]
    assert result.installed_path == f"tools/yara_forge/{TAG}"
    assert _update_rules(config)["details"] == f"version_before={TAG};version_after={TAG}"


@pytest.mark.skipif(os.name == "nt", reason="making a symbolic link needs a privilege on Windows")
def test_a_record_that_leads_through_a_loop_of_links_does_not_fail_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-021: a stale record under a loop (``Path.resolve`` raises for it on Python 3.12) is just not the release before."""
    _Upstream(monkeypatch)
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    config = _tools_yaml(tmp_path, yara_forge=(loop / TAG).as_posix())
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir(parents=True)

    result = _install(tmp_path, config)

    assert result.status == "success"
    assert _releases(tmp_path) == ["20260101", TAG]


def test_an_unreadable_record_before_does_not_fail_a_committed_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """YRS-021: not being able to look at the release before is a warning after the commit."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    (tmp_path / "tools" / "yara_forge" / "20260101").mkdir()
    upstream.publish(tag="20261201")

    def _denied(_directory: Path) -> bool:
        msg = "permission denied"
        raise PermissionError(msg)

    monkeypatch.setattr("atoami.tool_setup.handlers.yara_forge.is_release", _denied)
    result = _install(tmp_path, config, action="update")

    assert result.status == "success"
    assert _releases(tmp_path) == ["20260101", TAG, "20261201"]
    assert "could not look for older releases" in capsys.readouterr().err


# --- the lock, pin, list and dry-run -------------------------------------------------------------------------------------


def test_the_lock_does_not_cover_it_and_pin_does_not_take_it(tmp_path: Path) -> None:
    """YRS-015: a leftover entry is an unknown tool to whoever reads the lock, and ``pin`` has no such tool."""
    path = tmp_path / "lock.yaml"
    entry = {"version": TAG, "url": URL.format(tag=TAG, package="core"), "sha256": "0" * 64}
    path.write_text(yaml.safe_dump({"tools": {"yara_forge": {"core": entry}}}), encoding="utf-8")

    with pytest.raises(ValueError, match="(?s)E_SETUP_CONFIG_INVALID.*unknown tool 'yara_forge'"):
        load_setup_lock(path)
    assert "yara_forge" not in PINNABLE_TOOLS


def test_a_leftover_lock_entry_does_not_stop_its_own_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-015: ``install --tool yara_forge`` reads no lock."""
    _Upstream(monkeypatch)
    path = tmp_path / "lock.yaml"
    path.write_text("tools:\n  yara_forge: {}\n", encoding="utf-8")
    orchestrator = ToolSetupOrchestrator(SetupToolsSettings(), SetupLockSource(path))

    (result,) = orchestrator.execute("install", ["yara_forge"], tools_root=tmp_path / "tools", config_path=_tools_yaml(tmp_path))

    assert result.status == "success"


def test_list_and_dry_run_ask_nothing_of_github_and_show_no_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-015: no ``pinned`` key for it in ``list`` or in its dry-run step."""
    upstream = _Upstream(monkeypatch)
    orchestrator = ToolSetupOrchestrator(SetupToolsSettings(), write_lock(tmp_path / "setup-tools.lock.yaml", {}))

    (step,) = orchestrator.to_json_serializable(orchestrator.plan("install", ["yara_forge"]))

    assert "pinned" not in step
    assert "yara_forge" not in orchestrator.pinned_tools()
    assert upstream.requests == []


def test_every_host_can_install_it() -> None:
    """YRS-015: the packages are data, so no host is refused."""
    assert _handler().unavailable_reason() is None


# --- update-rules ----------------------------------------------------------------------------------------------------------


def _update_rules(config: Path) -> dict[str, object]:
    (result,) = execute_update_rules(["yara_forge"], tools_config_path=config, settings=SetupToolsSettings())
    return result


def test_update_rules_places_the_latest_release_beside_the_recorded_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-022: the new release goes beside the recorded one, the record moves, and there are no ``artifacts``."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    upstream.publish(tag="20261201")

    result = _update_rules(config)

    target = tmp_path / "tools" / "yara_forge" / "20261201"
    assert result == {
        "tool": "yara_forge",
        "action": "update-rules",
        "status": "success",
        "installed_path": target.as_posix(),
        "details": f"version_before={TAG};version_after=20261201",
    }
    assert _recorded(config)["yara_forge"] == target.as_posix()
    assert _releases(tmp_path) == [TAG, "20261201"]
    assert _update_rules(config)["details"] == "version_before=20261201;version_after=20261201"


@pytest.mark.parametrize("state", ["not_recorded", "gone", "not_a_tag", "not_under_yara_forge"])
def test_update_rules_needs_a_placement_setup_tools_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """YRS-022: ``E_SETUP_TOOL_NOT_INSTALLED`` before GitHub is asked, for the run and for ``--dry-run``."""
    upstream = _Upstream(monkeypatch)
    directories = {"gone": tmp_path / "yara_forge" / TAG, "not_a_tag": tmp_path / "yara_forge" / "mine", "not_under_yara_forge": tmp_path / TAG}
    directory = directories.get(state)
    if directory is not None and state != "gone":
        directory.mkdir(parents=True)
    config = _tools_yaml(tmp_path, **({} if directory is None else {"yara_forge": directory.as_posix()}), rg="rg")

    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED.*install --tool yara_forge"):
        _update_rules(config)
    with pytest.raises(ValueError, match="E_SETUP_TOOL_NOT_INSTALLED"):
        plan_update_rules(["yara_forge"], tools_config_path=config)

    assert upstream.requests == []


def test_update_rules_dry_run_asks_nothing_of_github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """YRS-022: only the record is checked."""
    upstream = _Upstream(monkeypatch)
    config = _tools_yaml(tmp_path)
    _install(tmp_path, config)
    upstream.requests.clear()

    (step,) = plan_update_rules(["yara_forge"], tools_config_path=config)

    assert (step["tool"], step["action"]) == ("yara_forge", "update-rules")
    assert upstream.requests == []
