# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The setup lock and the digest check on install (14章 STL-026..STL-029, STL-036).

Nothing is downloaded: ``download_file`` is replaced by ``FakeUpstream``, so a test serves
the bytes an install receives and the bytes the lock pins independently.
"""

# ruff: noqa: S101

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

from atoami.cli import main
from atoami.tool_setup.handlers.capa import CapaSetupHandler
from atoami.tool_setup.handlers.evtx_dump import EvtxDumpSetupHandler
from atoami.tool_setup.handlers.floss import FlossSetupHandler
from atoami.tool_setup.handlers.hayabusa import HayabusaSetupHandler
from atoami.tool_setup.handlers.pstrings import PstringsSetupHandler
from atoami.tool_setup.handlers.rg import RgSetupHandler
from atoami.tool_setup.handlers.volatility3 import Volatility3SetupHandler
from atoami.tool_setup.handlers.yara_x import YaraXSetupHandler
from atoami.tool_setup.lock import SetupLock, SetupLockSource, load_setup_lock, render_setup_lock
from atoami.tool_setup.settings import SetupToolsSettings
from tests.setup_lock_support import FakeUpstream, FakeUv, lock_text, sha256_of, write_lock, write_requirements_file

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.tool_setup.base import ToolSetupHandler

_GOOD = "ab" * 32


# ---------------------------------------------------------------------------
# The lock file's schema (design ch.5)
# ---------------------------------------------------------------------------


def _entry(**overrides: object) -> dict[str, object]:
    return {"version": "1.0.0", "url": "https://example.invalid/a.zip", "sha256": _GOOD, **overrides}


def _write(tmp_path: Path, document: object) -> Path:
    path = tmp_path / "setup-tools.lock.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


_ZIP = {"url": "https://example.invalid/AmcacheParser.zip"}


@pytest.mark.parametrize(
    "unsigned_files",
    [
        {},
        {"e_sqlite3.dll": "AB" * 32},
        {"e_sqlite3.dll": "ab" * 31},
        {"": _GOOD},
        {"/abs/e.dll": _GOOD},
        {"a/../e.dll": _GOOD},
        {"./e.dll": _GOOD},
        {"a//e.dll": _GOOD},
        {"a\\e.dll": _GOOD},
        {"C:/outside/e.dll": _GOOD},
        {"C:e.dll": _GOOD},
    ],
    ids=["empty", "uppercase", "short", "empty-path", "absolute", "parent", "dot", "empty-part", "backslash", "drive-absolute", "drive-relative"],
)
def test_an_invalid_unsigned_files_map_is_refused(tmp_path: Path, unsigned_files: dict[str, str]) -> None:
    """STL-053: the map is non-empty, its paths are relative and /-separated, and its values are 64 lowercase hex digits."""
    path = _write(tmp_path, {"tools": {"eztools": {"AmcacheParser": {**_ZIP, "unsigned_files": unsigned_files}}}})

    with pytest.raises(ValueError, match="^E_SETUP_CONFIG_INVALID"):
        load_setup_lock(path)


def test_unsigned_files_belong_to_an_ez_tools_zip_only(tmp_path: Path) -> None:
    path = _write(tmp_path, {"tools": {"hayabusa": {"windows-x64": _entry(unsigned_files={"a.dll": _GOOD})}}})

    with pytest.raises(ValueError, match="^E_SETUP_CONFIG_INVALID"):
        load_setup_lock(path)


def test_unsigned_files_round_trip_in_path_order_and_an_archive_without_them_writes_none(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        {
            "tools": {
                "eztools": {
                    "AmcacheParser": {**_ZIP, "unsigned_files": {"z.so": _GOOD, "a/e.dll": _GOOD}},
                    "RECmd": {"url": "https://example.invalid/RECmd.zip"},
                }
            }
        },
    )
    lock = load_setup_lock(path)
    assert lock is not None

    text = render_setup_lock(lock)

    assert yaml.safe_load(text)["tools"]["eztools"]["AmcacheParser"]["unsigned_files"] == {"a/e.dll": _GOOD, "z.so": _GOOD}
    assert list(yaml.safe_load(text)["tools"]["eztools"]["AmcacheParser"]["unsigned_files"]) == ["a/e.dll", "z.so"]
    assert "unsigned_files" not in yaml.safe_load(text)["tools"]["eztools"]["RECmd"]


def test_a_missing_lock_is_not_an_error_to_read(tmp_path: Path) -> None:
    """Whether that is a failure is the caller's: install says E_SETUP_NOT_PINNED, pin starts a new lock."""
    assert load_setup_lock(tmp_path / "absent.yaml") is None


@pytest.mark.parametrize(
    ("document", "why"),
    [
        ({"tools": {"hayabusa": {"windows-x64": _entry(extra=1)}}}, "unknown field"),
        ({"tools": {"hayabusa": {"windows-x64": _entry(sha256="AB" * 32)}}}, "uppercase digest"),
        ({"tools": {"hayabusa": {"windows-x64": _entry(sha256="ab" * 31)}}}, "short digest"),
        ({"tools": {"hayabusa": {"windows-x64": _entry(url="http://example.invalid/a.zip")}}}, "http URL"),
        ({"tools": {"hayabusa": {"windows-x64": {"url": "https://example.invalid/a.zip", "sha256": _GOOD}}}}, "versioned artifact without a version"),
        ({"tools": {"hayabusa": {"macos-arm64": _entry()}}}, "unknown artifact key"),
        ({"tools": {"hayabusa": {"windows-x64": _entry()}, "volatility3": {}}}, "volatility3 is not in the lock"),
        ({"tools": {"ntfs_log_tracker": {"windows-x64": _entry(version="1.9")}}}, "a retired tool"),
        ({"tools": {"eztools": {"RECmd": _entry()}}}, "an EZ Tools zip has no version"),
        ({"packages": {}}, "unknown top-level key"),
        (["not", "a", "mapping"], "not a mapping"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_an_invalid_lock_is_rejected_whole_with_the_config_error(tmp_path: Path, document: object, why: str) -> None:  # noqa: ARG001 -- why names the case in the report
    with pytest.raises((ValueError, TypeError), match=r"^E_SETUP_CONFIG_INVALID"):
        load_setup_lock(_write(tmp_path, document))


_UNSAFE_NAMES = ["", ".", "..", "/", "../x", "a/b", "a\\b", "C:x", "C:\\x", "\\\\host\\share", "/tmp/elsewhere", "v1.0\x00"]


@pytest.mark.parametrize("version", _UNSAFE_NAMES)
@pytest.mark.parametrize("tool", ["hayabusa", "evtx_dump", "pstrings", "rg", "yara_x", "capa", "floss"])
def test_a_version_that_is_not_a_plain_directory_name_is_rejected(tmp_path: Path, tool: str, version: str) -> None:
    """The version names the directory an installation replaces; it must not reach outside tools_root or be empty."""
    with pytest.raises((ValueError, TypeError), match=r"^E_SETUP_CONFIG_INVALID"):
        load_setup_lock(_write(tmp_path, {"tools": {tool: {"windows-x64": _entry(version=version)}}}))


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid/",
        "https://example.invalid/dir/..",
        "https://example.invalid/C:\\temp\\victim.zip",
        "https://example.invalid/a\\b.zip",
    ],
)
@pytest.mark.parametrize("tool", ["hayabusa", "evtx_dump", "pstrings", "rg", "yara_x", "capa", "floss"])
def test_a_url_whose_file_name_is_not_a_plain_name_is_rejected_where_the_name_is_installed(tmp_path: Path, tool: str, url: str) -> None:
    """Hayabusa and evtx_dump are installed under the name their URL ends in, and pstrings saves and unpacks its archive under it."""
    with pytest.raises((ValueError, TypeError), match=r"^E_SETUP_CONFIG_INVALID"):
        load_setup_lock(_write(tmp_path, {"tools": {tool: {"windows-x64": _entry(url=url)}}}))


def test_ordinary_versions_are_accepted(tmp_path: Path) -> None:
    """The check is for names, not a ban on dots: 4.1.0 and 10.0.14 are fine."""
    lock = load_setup_lock(
        _write(
            tmp_path,
            {
                "tools": {
                    "hayabusa": {"windows-x64": _entry(version="4.1.0", url="https://example.invalid/hayabusa-4.1.0-win-x64.zip")},
                    "eztools": {"dotnet-linux-x86_64": _entry(version="10.0.14")},
                },
            },
        ),
    )

    assert lock is not None


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize("version", ["", "..", "/abs", "a/b"])
def test_an_unsafe_version_in_the_lock_changes_nothing_on_install_or_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, version: str
) -> None:
    """The lock is rejected whole before any request: the older version, its siblings and tools.yaml stay as they were."""
    upstream = FakeUpstream(monkeypatch)
    url = "https://example.invalid/evtx_dump-v1.0.0.exe"
    digest = upstream.serve(url, b"payload")
    lock_path = tmp_path / "setup-tools.lock.yaml"
    tools_root = tmp_path / "tools"
    older = tools_root / "evtx_dump" / "0.12.2" / "evtx_dump-v0.12.2.exe"
    older.parent.mkdir(parents=True)
    older.write_bytes(b"older")
    sentinel = tmp_path / "elsewhere" / "sentinel"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b"keep")
    config_path = tmp_path / "tools.yaml"
    config_path.write_text("tools:\n  evtx_dump: tools/evtx_dump/0.12.2/evtx_dump-v0.12.2.exe\n", encoding="utf-8")
    config_before = config_path.read_bytes()
    lock_path.write_text(
        yaml.safe_dump(
            {"tools": {"evtx_dump": {"windows-x64": {"version": version.replace("/abs", str(sentinel.parent)), "url": url, "sha256": digest}}}}
        ),
        encoding="utf-8",
    )
    handler = EvtxDumpSetupHandler(SetupToolsSettings(), SetupLockSource(lock_path), platform="win32")

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        getattr(handler, action)(tools_root=tools_root, config_path=config_path)

    assert upstream.requests == []
    assert older.read_bytes() == b"older"
    assert sentinel.read_bytes() == b"keep"
    assert config_path.read_bytes() == config_before
    assert sorted(path.name for path in (tools_root / "evtx_dump").iterdir()) == ["0.12.2"]


def test_an_unparsable_lock_is_the_config_error_too(tmp_path: Path) -> None:
    path = tmp_path / "setup-tools.lock.yaml"
    path.write_text("tools: [unclosed", encoding="utf-8")

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        load_setup_lock(path)


def test_the_eztools_entries_follow_the_documented_shape(tmp_path: Path) -> None:
    """A zip names its URL alone (it is verified by signature); the runtime carries a version and a digest (design ch.5)."""
    lock = load_setup_lock(
        _write(
            tmp_path,
            {
                "tools": {
                    "eztools": {
                        "RECmd": {"url": "https://example.invalid/RECmd.zip"},
                        "dotnet-linux-x86_64": _entry(version="10.0.14"),
                    },
                },
            },
        ),
    )

    assert lock is not None
    assert lock.tools["eztools"]["RECmd"].version is None
    assert lock.tools["eztools"]["RECmd"].sha256 is None
    assert lock.tools["eztools"]["dotnet-linux-x86_64"].version == "10.0.14"
    assert lock.tools["eztools"]["dotnet-linux-x86_64"].sha256 == _GOOD


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"url": "https://example.invalid/RECmd.zip", "sha256": _GOOD}, "must not carry a sha256"),
        ({"url": "https://example.invalid/RECmd.zip", "version": "1.0"}, "must not carry one"),
    ],
    ids=["sha256", "version"],
)
def test_an_eztools_archive_in_the_lock_carries_neither_a_digest_nor_a_version(tmp_path: Path, entry: dict[str, str], message: str) -> None:
    """STL-028: a zip with a ``sha256`` is a lock from before ADR-0046 or a hand edit; either is refused."""
    with pytest.raises(ValueError, match=rf"(?s)^E_SETUP_CONFIG_INVALID.*{message}"):
        load_setup_lock(_write(tmp_path, {"tools": {"eztools": {"RECmd": entry}}}))


def test_the_runtime_and_every_other_tool_still_need_a_digest(tmp_path: Path) -> None:
    """Only an archive verified by signature may go without one."""
    for tool, key, extra in (("eztools", "dotnet-linux-x86_64", {"version": "10.0.14"}), ("hayabusa", "windows-x64", {"version": "4.1.0"})):
        with pytest.raises(ValueError, match=r"(?s)^E_SETUP_CONFIG_INVALID.*requires a sha256"):
            load_setup_lock(_write(tmp_path, {"tools": {tool: {key: {"url": "https://example.invalid/a.zip", **extra}}}}))


def test_the_rendered_lock_is_deterministic_and_reads_back_equal() -> None:
    """Equal locks are equal files, so a re-pin that changes nothing leaves no diff."""
    lock = SetupLock.model_validate(
        {
            "tools": {
                "evtx_dump": {"windows-x64": _entry(version="0.11.2")},
                "hayabusa": {"linux-x86_64": _entry(), "windows-x64": _entry()},
            },
        },
    )

    text = render_setup_lock(lock)

    assert text.startswith("# Generated by `atoami setup-tools pin`")
    # Tools and artifacts come out in the documented order, whatever order they were given in.
    assert text.index("hayabusa:") < text.index("evtx_dump:")
    assert text.index("windows-x64:") < text.index("linux-x86_64:")
    assert render_setup_lock(lock) == text
    assert SetupLock.model_validate(yaml.safe_load(text)) == lock


def test_a_version_that_looks_like_a_number_stays_a_string() -> None:
    """A version such as "1.9" must not come back from the file as the float 1.9."""
    lock = SetupLock.model_validate({"tools": {"hayabusa": {"windows-x64": _entry(version="1.9")}}})

    reread = SetupLock.model_validate(yaml.safe_load(render_setup_lock(lock)))

    assert reread.tools["hayabusa"]["windows-x64"].version == "1.9"


# ---------------------------------------------------------------------------
# STL-026 / STL-027: a digest mismatch stops install and changes nothing
# ---------------------------------------------------------------------------


#: zipfile stamps the current local time when it gets a name string; a fixed date_time keeps
#: every archive a helper builds byte-identical across calls, so digest comparisons are stable.
_ZIP_DATE_TIME = (2026, 1, 1, 0, 0, 0)


def _zip_entry(name: str) -> zipfile.ZipInfo:
    return zipfile.ZipInfo(name, date_time=_ZIP_DATE_TIME)


def _hayabusa_zip(payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(_zip_entry("hayabusa-win-x64.exe"), payload)
        archive.writestr(_zip_entry("config/profiles.yaml"), "minimal:\n")
    return buffer.getvalue()


def _pstrings_zip(payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(_zip_entry("pstrings-v1.0.0-x86_64-pc-windows-msvc/pstrings.exe"), payload)
    return buffer.getvalue()


def _rg_zip(payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(_zip_entry("ripgrep-15.2.0-x86_64-pc-windows-msvc/rg.exe"), payload)
    return buffer.getvalue()


def _yara_x_zip(payload: bytes) -> bytes:
    # Upstream's archive holds the executable at its root, not under a directory.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(_zip_entry("yr.exe"), payload)
    return buffer.getvalue()


#: tool -> (handler factory, artifact key, url, the file the artifact is, version)
_LOCKED_TOOLS: dict[str, tuple[Callable[[SetupLockSource], ToolSetupHandler], str, str, Callable[[bytes], bytes], str]] = {
    "hayabusa": (
        lambda source: HayabusaSetupHandler(SetupToolsSettings(), source, platform="win32"),
        "windows-x64",
        "https://example.invalid/hayabusa-win-x64.zip",
        _hayabusa_zip,
        "1.0.0",
    ),
    "evtx_dump": (
        lambda source: EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32"),
        "windows-x64",
        "https://example.invalid/evtx_dump-v1.0.0.exe",
        lambda payload: payload,
        "1.0.0",
    ),
    "pstrings": (
        lambda source: PstringsSetupHandler(SetupToolsSettings(), source, platform="win32"),
        "windows-x64",
        "https://example.invalid/pstrings-v1.0.0-x86_64-pc-windows-msvc.zip",
        _pstrings_zip,
        "1.0.0",
    ),
    "rg": (
        lambda source: RgSetupHandler(SetupToolsSettings(), source, platform="win32"),
        "windows-x64",
        "https://example.invalid/ripgrep-15.2.0-x86_64-pc-windows-msvc.zip",
        _rg_zip,
        "15.2.0",
    ),
    "yara_x": (
        lambda source: YaraXSetupHandler(SetupToolsSettings(), source, platform="win32"),
        "windows-x64",
        "https://example.invalid/yara-x-v1.23.0-x86_64-pc-windows-msvc.zip",
        _yara_x_zip,
        "1.23.0",
    ),
}


class _Spy:
    """Records every extraction and every process start an install attempts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.extractions: list[Path] = []
        self.launches: list[object] = []
        from atoami.tool_setup._download import extract_zip  # noqa: PLC0415

        def _extract(archive: Path, target: Path) -> None:
            self.extractions.append(archive)
            extract_zip(archive, target)

        def _run(command: object, **_kwargs: object) -> None:
            self.launches.append(command)

        monkeypatch.setattr("atoami.tool_setup.handlers.hayabusa.extract_zip", _extract)
        monkeypatch.setattr("atoami.tool_setup.handlers.hayabusa.run_setup_step", _run)
        monkeypatch.setattr("atoami.tool_setup.handlers.evtx_dump.run_setup_step", _run)
        monkeypatch.setattr("atoami.tool_setup.handlers.archive_tool.run_setup_step", _run)

        from atoami.tool_setup._download import extract_zip_checked  # noqa: PLC0415

        def _extract_checked(archive: Path, target: Path) -> None:
            self.extractions.append(archive)
            extract_zip_checked(archive, target)

        monkeypatch.setattr("atoami.tool_setup.handlers.archive_tool.extract_zip_checked", _extract_checked)


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()} if root.exists() else {}


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize("tool", list(_LOCKED_TOOLS))
def test_a_digest_mismatch_stops_install_and_leaves_everything_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, action: str
) -> None:
    """STL-026 / STL-027: the pinned bytes install once; then upstream serves different bytes.

    The mismatch is reported with the pin command, nothing is unpacked or run, and the
    installed tree, tools.yaml and the working directories are exactly as they were.
    """
    factory, key, url, wrap, version = _LOCKED_TOOLS[tool]
    upstream = FakeUpstream(monkeypatch)
    spy = _Spy(monkeypatch)
    digest = upstream.serve(url, wrap(b"pinned"))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {tool: {key: (version, url, digest)}})
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    run = getattr(factory(source), action)
    run(tools_root=tools_root, config_path=config_path)
    tree_before, config_before, dirs_before = _tree(tools_root), config_path.read_bytes(), sorted(p.name for p in tmp_path.iterdir())
    extractions_before = len(spy.extractions)

    upstream.files[url] = wrap(b"replaced upstream")
    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH") as raised:
        getattr(factory(source), action)(tools_root=tools_root, config_path=config_path)

    message = str(raised.value)
    assert url in message
    assert digest in message
    assert sha256_of(wrap(b"replaced upstream")) in message
    assert f"setup-tools pin --tool {tool}" in message
    assert len(spy.extractions) == extractions_before, "a mismatching archive was unpacked"
    assert _tree(tools_root) == tree_before
    assert config_path.read_bytes() == config_before
    assert sorted(p.name for p in tmp_path.iterdir()) == dirs_before, "a working file was left beside the installation"


@pytest.mark.parametrize("tool", list(_LOCKED_TOOLS))
def test_a_first_install_that_fails_the_digest_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """STL-027: with no previous installation, "as it was" is no tools root and no tools.yaml."""
    factory, key, url, wrap, version = _LOCKED_TOOLS[tool]
    upstream = FakeUpstream(monkeypatch)
    spy = _Spy(monkeypatch)
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {tool: {key: (version, url, sha256_of(wrap(b"pinned")))}})
    upstream.files[url] = wrap(b"something else")
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH"):
        factory(source).install(tools_root=tools_root, config_path=config_path)

    assert spy.extractions == []
    assert spy.launches == []
    assert not config_path.exists()
    assert _tree(tools_root) == {}
    leftovers = list(tools_root.rglob("*")) if tools_root.exists() else []
    assert leftovers == [] or all(path.is_dir() for path in leftovers), f"files were left behind: {leftovers}"


def test_the_verified_file_is_the_one_that_is_unpacked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """STL-029: upstream changes the file after it was checked; what is unpacked is what was checked.

    An implementation that checked one download and unpacked a second would install the
    changed bytes. The fake serves the pinned bytes once and different bytes after that.
    """
    factory, key, url, wrap, version = _LOCKED_TOOLS["hayabusa"]
    upstream = FakeUpstream(monkeypatch)
    spy = _Spy(monkeypatch)
    pinned = wrap(b"pinned")
    served = iter([pinned])
    original = upstream._download  # noqa: SLF001

    def _once_then_different(request_url: str, target: Path) -> None:
        try:
            next(served)
        except StopIteration:
            upstream.files[request_url] = wrap(b"changed after the check")
        original(request_url, target)

    monkeypatch.setattr("atoami.tool_setup._download.download_file", _once_then_different)
    upstream.files[url] = pinned
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"hayabusa": {key: (version, url, sha256_of(pinned))}})
    monkeypatch.setattr(HayabusaSetupHandler, "_run_update_rules", staticmethod(lambda _path: "skipped"))

    factory(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert len(spy.extractions) == 1
    assert upstream.requests == [url], "the artifact was fetched more than once"
    installed = tmp_path / "tools" / "hayabusa" / "1.0.0" / "hayabusa-win-x64.exe"
    assert installed.read_bytes() == b"pinned"


# ---------------------------------------------------------------------------
# STL-028: not pinned
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", list(_LOCKED_TOOLS))
@pytest.mark.parametrize("lock_state", ["absent", "other-tool-only"])
def test_a_tool_the_lock_does_not_name_is_refused_before_anything_is_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, lock_state: str
) -> None:
    """STL-028: E_SETUP_NOT_PINNED with the pin command; no request, no tools root, no tools.yaml."""
    factory, *_ = _LOCKED_TOOLS[tool]
    upstream = FakeUpstream(monkeypatch)
    other = "evtx_dump" if tool != "evtx_dump" else "hayabusa"
    lock_path = tmp_path / "setup-tools.lock.yaml"
    if lock_state == "other-tool-only":
        _factory, key, url, _wrap, version = _LOCKED_TOOLS[other]
        write_lock(lock_path, {other: {key: (version, url, _GOOD)}})
    source = SetupLockSource(lock_path)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED") as raised:
        factory(source).install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert f"setup-tools pin --tool {tool}" in str(raised.value)
    assert upstream.requests == []
    assert not (tmp_path / "tools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_a_lock_that_pins_another_environment_does_not_satisfy_this_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Linux entry is no substitute for the Windows one."""
    upstream = FakeUpstream(monkeypatch)
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"evtx_dump": {"linux-x86_64": ("1.0.0", "https://example.invalid/e", _GOOD)}})

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED: .*\(windows-x64\)"):
        EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "t.yaml")

    assert upstream.requests == []


def test_an_invalid_lock_stops_a_lock_tool_but_not_volatility3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock is rejected whole for the tools it covers; volatility3 never reads it."""
    lock_path = tmp_path / "setup-tools.lock.yaml"
    lock_path.write_text("tools: {hayabusa: {windows-x64: {url: 'http://insecure', sha256: x}}}", encoding="utf-8")
    source = SetupLockSource(lock_path)

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        EvtxDumpSetupHandler(SetupToolsSettings(), source, platform="win32").install(tools_root=tmp_path / "tools", config_path=tmp_path / "t.yaml")

    FakeUv(monkeypatch)
    handler = Volatility3SetupHandler(SetupToolsSettings(), write_requirements_file(tmp_path / "volatility3-requirements.txt"))

    result = handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "t.yaml")

    assert result.artifacts == []
    assert result.sources is not None


# ---------------------------------------------------------------------------
# list / --dry-run / results output (design ch.11「出力」)
# ---------------------------------------------------------------------------


def test_list_reports_what_the_lock_names_for_this_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    lock_path = tmp_path / "setup-tools.lock.yaml"
    write_lock(
        lock_path,
        {
            "hayabusa": {"windows-x64": ("4.1.0", "https://example.invalid/h.zip", _GOOD)},
        },
    )
    # One process-wide platform, which is what every handler reads when it is not told one.
    monkeypatch.setattr("sys.platform", "win32")

    rc = main(
        [
            "setup-tools",
            "list",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(lock_path),
            "--volatility3-requirements",
            str(tmp_path / "none.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["setup_lock"] == str(lock_path)
    assert payload["pinned"]["hayabusa"] == [{"name": "windows-x64", "url": "https://example.invalid/h.zip", "sha256": _GOOD, "version": "4.1.0"}]
    assert payload["pinned"]["evtx_dump"] is None, "an unpinned tool is reported as null"
    assert payload["pinned"]["volatility3"] is None, "no requirements file, nothing pinned for volatility3"


def test_a_dry_run_of_an_unpinned_tool_does_not_fail_and_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The preview fetches nothing, so --all keeps every other tool's plan (design ch.11「出力」)."""
    rc = main(
        [
            "setup-tools",
            "install",
            "--all",
            "--dry-run",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(tmp_path / "none.yaml"),
            "--volatility3-requirements",
            str(tmp_path / "none.txt"),
            "--speakeasy-requirements",
            str(tmp_path / "speakeasy-requirements.txt"),
        ],
    )

    assert rc == 0
    steps = {step["tool"]: step for step in json.loads(capsys.readouterr().out)["steps"]}
    unpinned = steps["evtx_dump"]
    assert unpinned["pinned"] is None
    assert "E_SETUP_NOT_PINNED" in unpinned["summary"] or "Cannot be installed on this host" in unpinned["summary"]
    assert steps["volatility3"]["pinned"] is None
    assert steps["volatility3"]["summary"].startswith("Not pinned: E_SETUP_NOT_PINNED")


def test_the_install_output_reports_artifacts_for_lock_tools_and_sources_for_volatility3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    upstream = FakeUpstream(monkeypatch)
    digest = upstream.serve("https://example.invalid/evtx_dump-v1.0.0-x86_64-unknown-linux-gnu", b"\x7fELF" + bytes(60))
    lock_path = tmp_path / "setup-tools.lock.yaml"
    write_lock(lock_path, {"evtx_dump": {"linux-x86_64": ("1.0.0", "https://example.invalid/evtx_dump-v1.0.0-x86_64-unknown-linux-gnu", digest)}})
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr("atoami.tool_setup._platform._platform.machine", lambda: "x86_64")
    monkeypatch.setattr("atoami.tool_setup.handlers.evtx_dump.run_setup_step", lambda *_a, **_k: None)

    rc = main(
        [
            "setup-tools",
            "install",
            "--tool",
            "evtx_dump",
            "--setup-config",
            "config/setup-tools.yaml",
            "--setup-lock",
            str(lock_path),
            "--tools-root",
            str(tmp_path / "tools"),
            "--tools-config",
            str(tmp_path / "tools.yaml"),
        ],
    )

    assert rc == 0
    result = json.loads(capsys.readouterr().out)["results"][0]
    assert result["artifacts"] == [
        {"name": "linux-x86_64", "url": "https://example.invalid/evtx_dump-v1.0.0-x86_64-unknown-linux-gnu", "sha256": digest, "version": "1.0.0"},
    ]
    assert "sources" not in result


def test_a_lock_that_is_a_json_document_round_trips_through_lock_text() -> None:
    """lock_text (the test fixture) writes what the loader reads: the fixture is not a second dialect."""
    text = lock_text({"hayabusa": {"windows-x64": ("1.0.0", "https://example.invalid/a.zip", hashlib.sha256(b"x").hexdigest())}})

    assert SetupLock.model_validate(yaml.safe_load(text)).tools["hayabusa"]["windows-x64"].version == "1.0.0"


def test_yara_x_installs_the_executable_from_the_archive_root_under_its_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AFT-015: upstream's archive holds `yr.exe` at its root; it is placed as `yara_x/<version>/yr.exe` and recorded as `tools.yara_x`."""
    factory, key, url, wrap, version = _LOCKED_TOOLS["yara_x"]
    upstream = FakeUpstream(monkeypatch)
    _Spy(monkeypatch)
    digest = upstream.serve(url, wrap(b"yr"))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"yara_x": {key: (version, url, digest)}})
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    result = factory(source).install(tools_root=tools_root, config_path=config_path)

    assert (tools_root / "yara_x" / version / "yr.exe").read_bytes() == b"yr"
    assert result.installed_path == (tools_root / "yara_x" / version / "yr.exe").as_posix()
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"]["yara_x"] == result.installed_path


def _root_zip(executable: str) -> Callable[[bytes], bytes]:
    """An archive that holds only the executable, at its root, as capa's and FLOSS's zips do."""

    def wrap(payload: bytes) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(_zip_entry(executable), payload)
        return buffer.getvalue()

    return wrap


@pytest.mark.parametrize(
    ("handler_class", "tool", "executable", "url", "version"),
    [
        (CapaSetupHandler, "capa", "capa.exe", "https://example.invalid/capa-v10.0.0-windows.zip", "10.0.0"),
        (FlossSetupHandler, "floss", "floss.exe", "https://example.invalid/floss-v3.2.0-windows.zip", "3.2.0"),
    ],
)
def test_capa_and_floss_install_the_executable_from_the_archive_root_under_their_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler_class: type[CapaSetupHandler | FlossSetupHandler],
    tool: str,
    executable: str,
    url: str,
    version: str,
) -> None:
    """FTL-013: the executable at the zip's root is placed as `<tool>/<version>/<executable>` and recorded as `tools.<tool>`."""
    upstream = FakeUpstream(monkeypatch)
    _Spy(monkeypatch)
    digest = upstream.serve(url, _root_zip(executable)(tool.encode()))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {tool: {"windows-x64": (version, url, digest)}})
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"

    result = handler_class(SetupToolsSettings(), source, platform="win32").install(tools_root=tools_root, config_path=config_path)

    assert (tools_root / tool / version / executable).read_bytes() == tool.encode()
    assert result.installed_path == (tools_root / tool / version / executable).as_posix()
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["tools"][tool] == result.installed_path


def test_floss_has_no_linux_aarch64_build_and_is_refused_before_any_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FTL-013: upstream publishes none; ``list`` and ``install`` word it the same, and an empty lock does not turn it into ``E_SETUP_NOT_PINNED``."""
    upstream = FakeUpstream(monkeypatch)
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {})
    handler = FlossSetupHandler(SetupToolsSettings(), source, platform="linux", machine="aarch64")

    reason = handler.unavailable_reason()
    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED") as caught:
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert reason == str(caught.value)
    assert "aarch64" in reason
    assert upstream.requests == []
    for machine in ("x86_64", "amd64"):
        assert FlossSetupHandler(SetupToolsSettings(), source, platform="linux", machine=machine).unavailable_reason() is None
    assert CapaSetupHandler(SetupToolsSettings(), source, platform="linux", machine="aarch64").unavailable_reason() is None
