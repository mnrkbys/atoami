# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""MemProcFS from its release archives: the pin, the install and the hosts it cannot be installed on (14章 MPF-011, ADR-0231).

``uv`` is replaced (``FakeUv``) and so is the load check, which needs the real libraries.
"""

# ruff: noqa: S101

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.runners.memory.memprocfs_yara import reader_library_paths, yara_library_paths
from atoami.tool_setup import resolve
from atoami.tool_setup.handlers import memprocfs as handler_module
from atoami.tool_setup.handlers.memprocfs import PACKAGE_FILES, MemProcFSSetupHandler
from atoami.tool_setup.lock import SetupLockSource, load_setup_lock
from atoami.tool_setup.pin import PINNABLE_TOOLS, REQUIREMENTS_TOOLS, pin_tools
from atoami.tool_setup.requirements import RequirementsSource
from atoami.tool_setup.settings import MemProcFSSettings, SetupToolsSettings, load_setup_tools_settings
from tests.setup_lock_support import FakeUpstream, FakeUv, write_lock
from tests.test_setup_tools_volatility3 import _tree

if TYPE_CHECKING:
    from tests.loader_support import FakeLoader

_REPO = Path(__file__).resolve().parent.parent
_BASE = "https://github.com/ufrisk/MemProcFS/releases/download/v5.19/"
_NAMES = {
    "windows-x64": "MemProcFS_files_and_binaries_v5.19.5-win_x64-20261123.zip",
    "linux-x86_64": "MemProcFS_files_and_binaries_v5.19.5-linux_x64-20261123.tar.gz",
}
_URLS = {key: _BASE + name for key, name in _NAMES.items()}
_MAGIC = {".so": b"\x7fELF", ".dll": b"MZ", ".pyd": b"MZ"}
_HOSTS = {"windows-x64": ("win32", "AMD64"), "linux-x86_64": ("linux", "x86_64")}
#: In a release archive and not installed.
_NOT_TAKEN = ("memprocfs_example.py", "plugins/pym_procstruct/pym_procstruct.py", "leechcore.h")


def _members(key: str, *, drop: str | None = None, payloads: dict[str, bytes] | None = None) -> dict[str, bytes]:
    members = {name: _MAGIC.get(Path(name).suffix, b"") + name.encode() for name in PACKAGE_FILES[key]}
    members.update(dict.fromkeys(_NOT_TAKEN, b"not taken"))
    members.update(payloads or {})
    members.pop(drop or "", None)
    return members


def _archive(key: str, *, drop: str | None = None, payloads: dict[str, bytes] | None = None, extra: tuple[str, ...] = ()) -> bytes:
    """A release archive as the real ones lay out: the files at the root; the Windows zip separates directories with ``\\``."""
    members = {**_members(key, drop=drop, payloads=payloads), **dict.fromkeys(extra, b"")}
    buffer = io.BytesIO()
    if key == "windows-x64":
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in members.items():
                info = zipfile.ZipInfo("placeholder", date_time=(2026, 1, 1, 0, 0, 0))
                info.filename = name.replace("/", "\\")
                archive.writestr(info, data)
        return buffer.getvalue()
    # The bytes are hashed by more than one call of this function, so they must not depend on the clock.
    with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed, tarfile.open(fileobj=compressed, mode="w") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name if name.startswith("/") else f"./{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _site_packages(venv_dir: Path, key: str) -> Path:
    return venv_dir / "Lib" / "site-packages" if key == "windows-x64" else venv_dir / "lib" / "python3.13" / "site-packages"


class _Setup:
    """A handler for one host, with ``uv``, the download and the load check stood in for."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, key: str = "linux-x86_64", pinned: bool = True, machine: str | None = None
    ) -> None:
        self.tmp_path = tmp_path
        self.uv = FakeUv(monkeypatch)
        self.uv.on_create = lambda venv_dir: _site_packages(venv_dir, key).mkdir(parents=True)
        self.upstream = FakeUpstream(monkeypatch)
        digest = self.upstream.serve(_URLS[key], _archive(key))
        lock = write_lock(tmp_path / "setup-tools.lock.yaml", {"memprocfs": {key: ("5.19.5", _URLS[key], digest)}} if pinned else {})
        self.checks: list[list[str]] = []
        self.check_error: str | None = None
        monkeypatch.setattr(handler_module, "run_setup_step", self._load_check)
        platform, default_machine = _HOSTS[key]
        self.key = key
        self.handler = MemProcFSSetupHandler(SetupToolsSettings(), lock, platform=platform, machine=machine or default_machine)
        self.tools_root = tmp_path / "tools"
        self.config_path = tmp_path / "tools.yaml"

    def _load_check(self, command: list[str], *, tool: str, stage: str, failure_message: str) -> None:
        assert (tool, stage) == ("memprocfs", "load check")
        self.checks.append(command)
        if self.check_error is not None:
            msg = f"{failure_message}: {self.check_error}"
            raise RuntimeError(msg)

    def install(self, action: str = "install") -> Any:  # noqa: ANN401 -- the handler's result
        if not self.config_path.exists():
            self.config_path.write_text("{}\n", encoding="utf-8")
        return getattr(self.handler, action)(tools_root=self.tools_root, config_path=self.config_path)

    @property
    def venv(self) -> Path:
        return self.tools_root / "memprocfs" / "venv"

    @property
    def package(self) -> Path:
        return _site_packages(self.venv, self.key) / "memprocfs"


# ---------------------------------------------------------------------------
# The settings and the committed lock
# ---------------------------------------------------------------------------


def test_the_repository_names_the_release_page_in_both_the_defaults_and_setup_tools_yaml() -> None:
    assert load_setup_tools_settings(_REPO / "config" / "setup-tools.yaml").memprocfs == MemProcFSSettings()


def test_the_removed_pip_package_key_is_refused() -> None:
    with pytest.raises(ValueError, match="pip_package"):
        MemProcFSSettings(pip_package="memprocfs")  # type: ignore[call-arg]


def test_memprocfs_comes_before_sevenzip_and_is_pinned_in_the_lock() -> None:
    assert PINNABLE_TOOLS[-3:] == ("memprocfs", "sevenzip", "tesseract")
    assert "memprocfs" not in REQUIREMENTS_TOOLS


def test_the_committed_lock_pins_both_archives_of_one_version() -> None:
    lock = load_setup_lock(_REPO / "config" / "setup-tools.lock.yaml")
    assert lock is not None
    pinned = lock.tools["memprocfs"]

    assert sorted(pinned) == ["linux-x86_64", "windows-x64"]
    assert len({artifact.version for artifact in pinned.values()}) == 1
    assert pinned["windows-x64"].url.endswith(".zip")
    assert pinned["linux-x86_64"].url.endswith(".tar.gz")


# ---------------------------------------------------------------------------
# MPF-011: pin
# ---------------------------------------------------------------------------


def _release(monkeypatch: pytest.MonkeyPatch, names: list[str]) -> FakeUpstream:
    upstream = FakeUpstream(monkeypatch)
    for key, url in _URLS.items():
        upstream.serve(url, _archive(key))
    release = {"assets": [{"name": name, "browser_download_url": _BASE + name} for name in names]}
    monkeypatch.setattr(resolve, "fetch_latest_github_release", lambda _url, *, tool_key: release)  # noqa: ARG005
    return upstream


def _pin(tmp_path: Path, *, check: bool = False) -> Path:
    lock_path = tmp_path / "setup-tools.lock.yaml"
    pin_tools(
        ["memprocfs"],
        SetupToolsSettings(),
        SetupLockSource(lock_path),
        RequirementsSource(tmp_path / "volatility3-requirements.txt"),
        check=check,
        speakeasy_source=RequirementsSource(tmp_path / "speakeasy-requirements.txt", "speakeasy"),
    )
    return lock_path


def test_pin_takes_both_archives_of_one_version_and_not_the_unversioned_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    others = [
        "MemProcFS_files_and_binaries-win_x64-latest.zip",
        "MemProcFS_files_and_binaries_v5.19.5-linux_aarch64-20261123.tar.gz",
        "MemProcFS_files_and_binaries_v5.19.6-linux_x64-20261201.tar.gz",
    ]
    _release(monkeypatch, [*others, *_NAMES.values()])

    lock = load_setup_lock(_pin(tmp_path))

    assert lock is not None
    pinned = lock.tools["memprocfs"]
    assert {key: (artifact.version, artifact.url) for key, artifact in pinned.items()} == {key: ("5.19.5", url) for key, url in _URLS.items()}
    assert pinned["windows-x64"].sha256 == hashlib.sha256(_archive("windows-x64")).hexdigest()


@pytest.mark.parametrize("missing", ["windows-x64", "linux-x86_64"])
def test_pin_with_one_archive_missing_fails_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    _release(monkeypatch, [name for key, name in _NAMES.items() if key != missing])

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: .*both archives"):
        _pin(tmp_path)

    assert not (tmp_path / "setup-tools.lock.yaml").exists()


def test_pin_check_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _release(monkeypatch, list(_NAMES.values()))

    assert not _pin(tmp_path, check=True).exists()


# ---------------------------------------------------------------------------
# MPF-011: install and update
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize("key", ["windows-x64", "linux-x86_64"])
def test_only_the_listed_files_become_the_package_of_a_new_venv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, action: str) -> None:
    setup = _Setup(tmp_path, monkeypatch, key=key)

    result = setup.install(action)

    placed = {path.name for path in setup.package.iterdir()}
    assert placed == {*PACKAGE_FILES[key], "Symbols", "__init__.py"}
    assert (setup.package / "Symbols").is_dir()
    assert (setup.package / "__init__.py").read_text(encoding="utf-8") == "from .memprocfs import *\n"
    metadata = setup.package.parent / "memprocfs-5.19.5.dist-info" / "METADATA"
    assert metadata.read_text(encoding="utf-8") == "Metadata-Version: 2.1\nName: memprocfs\nVersion: 5.19.5\n"
    [record] = result.artifacts
    assert (record.name, record.version, record.url) == (key, "5.19.5", _URLS[key])
    assert result.details == "version=5.19.5"
    assert result.installed_path in setup.config_path.read_text(encoding="utf-8")
    [made] = setup.uv.created
    assert made.parent == setup.venv.parent, "made beside the installation, not in its place"
    assert made != setup.venv
    assert not made.exists()
    before_publication, command = setup.checks
    library = "leechcore.dll" if key == "windows-x64" else "leechcore.so"
    assert Path(before_publication[-1]) == made / (setup.package / library).relative_to(setup.venv)
    assert Path(command[0]) == Path(result.installed_path), "checked again where it is recorded"
    assert command[1:3] == ["-I", "-c"]
    assert Path(command[-1]) == setup.package / library
    for name in ("LcCreate", "LcGetOption", "LcRead", "LcClose", "import memprocfs", "memprocfs.Vmm"):
        assert name in command[3]


def test_every_library_placed_on_linux_is_one_the_shared_results_are_keyed_by(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    python = setup.venv / "bin" / "python"

    assert sorted(path.name for path in [*reader_library_paths(python), *yara_library_paths(python)]) == [
        "libMSCompression.so",
        "libpdbcrust.so",
        "libpdbcrust2.so",
        "vmmyara.so",
        "vmmyara2.so",
    ]
    assert reader_library_paths(python.with_suffix(".exe")) == [], "Windows keys nothing new"


def test_an_update_makes_the_venv_anew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing of an earlier installation, such as the packages a wheel brought, stays beside the package."""
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    earlier = setup.package.parent / "leechcorepyc"
    earlier.mkdir()
    (setup.package / "vmmpyc.abi3.so").write_bytes(b"\x7fELF")

    setup.install("update")

    assert not earlier.exists()
    assert not (setup.package / "vmmpyc.abi3.so").exists()


@pytest.mark.parametrize(
    ("key", "archive", "message"),
    [
        ("linux-x86_64", _archive("linux-x86_64", drop="vmmpyc.so"), "vmmpyc.so not found"),
        ("linux-x86_64", _archive("linux-x86_64", payloads={"vmm.so": b"MZ"}), "vmm.so in the release archive is not an executable"),
        ("linux-x86_64", _archive("linux-x86_64", extra=("/etc/escape",)), "could not be unpacked safely"),
        ("linux-x86_64", b"not an archive", "could not be unpacked safely"),
        ("windows-x64", _archive("windows-x64", drop="leechcore.dll"), "leechcore.dll not found"),
        ("windows-x64", _archive("windows-x64", payloads={"vmmpyc.pyd": b"\x7fELF"}), "vmmpyc.pyd in the release archive is not"),
        ("windows-x64", _archive("windows-x64", extra=("../escape",)), "could not be unpacked safely"),
        ("windows-x64", b"not an archive", "could not be unpacked safely"),
    ],
    ids=["missing", "not-elf", "escaping", "not-tar", "zip-missing", "zip-not-mz", "zip-escaping-backslash", "not-zip"],
)
def test_an_archive_that_cannot_be_used_restores_the_venv_and_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, archive: bytes, message: str
) -> None:
    setup = _Setup(tmp_path, monkeypatch, key=key)
    setup.install()
    before = _tree(setup.tools_root)
    recorded = setup.config_path.read_text(encoding="utf-8")
    # The lock still pins the digest of the good archive, so the bad one is handed over past the digest check.
    monkeypatch.setattr(handler_module, "download_pinned_or_replaced", lambda _artifact, _key, target, *, tool: target.write_bytes(archive) and None)  # noqa: ARG005

    with pytest.raises(RuntimeError, match=message):
        setup.install("update")

    assert _tree(setup.tools_root) == before
    assert setup.config_path.read_text(encoding="utf-8") == recorded


def test_a_package_that_does_not_load_restores_the_previous_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    before = _tree(setup.tools_root)
    recorded = setup.config_path.read_text(encoding="utf-8")
    setup.check_error = "libfoo.so: cannot open shared object file"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: memprocfs: the installed package does not load: libfoo"):
        setup.install("update")

    assert _tree(setup.tools_root) == before
    assert setup.config_path.read_text(encoding="utf-8") == recorded


def test_the_old_installation_stays_usable_while_the_new_one_is_fetched_and_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    (setup.package / "earlier").write_bytes(b"the installation in use")
    seen: list[str] = []
    download = handler_module.download_pinned_or_replaced
    load_check = handler_module.run_setup_step

    def _download(artifact: Any, key: str, target: Path, *, tool: str) -> None:  # noqa: ANN401 -- the lock's artifact
        assert (setup.package / "earlier").is_file()
        seen.append("download")
        download(artifact, key, target, tool=tool)

    def _check(command: list[str], **kwargs: str) -> None:
        seen.append("old in place" if (setup.package / "earlier").is_file() else "new in place")
        load_check(command, **kwargs)

    monkeypatch.setattr(handler_module, "download_pinned_or_replaced", _download)
    monkeypatch.setattr(handler_module, "run_setup_step", _check)

    setup.install("update")

    assert seen == ["download", "old in place", "new in place"]


def test_a_check_that_fails_at_the_final_path_puts_the_previous_installation_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    before = _tree(setup.tools_root)
    recorded = setup.config_path.read_text(encoding="utf-8")
    calls: list[str] = []

    def _check(command: list[str], **_kwargs: str) -> None:
        calls.append(command[0])
        if len(calls) == 2:
            msg = "E_SETUP_INSTALL_FAILED: memprocfs: the installed package does not load: moved"
            raise RuntimeError(msg)

    monkeypatch.setattr(handler_module, "run_setup_step", _check)

    with pytest.raises(RuntimeError, match="does not load: moved"):
        setup.install("update")

    assert _tree(setup.tools_root) == before
    assert setup.config_path.read_text(encoding="utf-8") == recorded


@pytest.mark.parametrize("versions", [("5.19.4", "5.19.5"), ("5.19.5", "5.19.5")], ids=["differ", "same"])
def test_a_lock_whose_two_archives_differ_in_version_is_refused(tmp_path: Path, versions: tuple[str, str]) -> None:
    lock = write_lock(
        tmp_path / "setup-tools.lock.yaml",
        {"memprocfs": {key: (version, _URLS[key], "0" * 64) for key, version in zip(("windows-x64", "linux-x86_64"), versions, strict=True)}},
    )

    if versions[0] == versions[1]:
        assert lock.load() is not None
    else:
        with pytest.raises(ValueError, match=r"E_SETUP_CONFIG_INVALID[\s\S]*must pin the same version"):
            lock.load()


def test_an_archive_whose_sha256_differs_from_the_lock_is_refused_and_nothing_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    before = _tree(setup.tools_root)
    setup.upstream.serve(_URLS[setup.key], _archive(setup.key, payloads={"LICENSE.txt": b"changed upstream"}))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH"):
        setup.install("update")

    assert _tree(setup.tools_root) == before


def test_no_pin_is_not_pinned_and_nothing_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch, pinned=False)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED: .*memprocfs"):
        setup.install()

    assert setup.uv.created == []
    assert not setup.tools_root.exists()
    assert setup.handler.pinned_view() is None, "--dry-run and list say so"
    assert setup.handler.plan_install().summary.startswith("Not pinned")


def test_no_uv_stops_before_the_venv_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    setup.install()
    before = _tree(setup.tools_root)

    def _missing() -> str:
        msg = "E_SETUP_UV_NOT_FOUND: no uv"
        raise RuntimeError(msg)

    monkeypatch.setattr(handler_module, "find_uv", _missing)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_UV_NOT_FOUND"):
        setup.install("update")

    assert _tree(setup.tools_root) == before


# ---------------------------------------------------------------------------
# MPF-011: the hosts it cannot be installed on, and the plan
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("machine", ["aarch64", "arm64"])
def test_linux_aarch64_is_not_implemented_and_nothing_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, machine: str) -> None:
    setup = _Setup(tmp_path, monkeypatch, machine=machine)

    reason = setup.handler.unavailable_reason()
    assert reason is not None
    assert reason.startswith("E_SETUP_NOT_IMPLEMENTED")
    for action in ("install", "update"):
        with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_IMPLEMENTED"):
            setup.install(action)

    assert setup.uv.created == []
    assert not setup.tools_root.exists()
    step = setup.handler.plan_install()
    assert step.summary == f"Cannot be installed on this host: {reason}", "--dry-run says so without failing"
    assert step.pinned is None


@pytest.mark.parametrize("key", ["windows-x64", "linux-x86_64"])
def test_the_plan_names_the_archive_it_would_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    setup = _Setup(tmp_path, monkeypatch, key=key)

    step = setup.handler.plan_install()

    assert step.source == "https://github.com/ufrisk/MemProcFS/releases"
    assert "MemProcFS 5.19.5" in step.summary
    [record] = step.pinned
    assert (record.name, record.url) == (key, _URLS[key])
    assert setup.handler.plan_update().summary.startswith("Refresh ")


def test_the_cli_pins_into_the_lock_and_lists_this_hosts_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _release(monkeypatch, list(_NAMES.values()))
    common = [
        "--setup-config",
        "config/setup-tools.yaml",
        "--setup-lock",
        str(tmp_path / "setup-tools.lock.yaml"),
        "--volatility3-requirements",
        str(tmp_path / "volatility3-requirements.txt"),
        "--speakeasy-requirements",
        str(tmp_path / "speakeasy-requirements.txt"),
    ]

    assert main(["setup-tools", "pin", "--tool", "memprocfs", *common]) == 0
    pinned = json.loads(capsys.readouterr().out)
    assert "memprocfs_requirements" not in pinned
    assert [result["artifact"] for result in pinned["results"]] == ["windows-x64", "linux-x86_64"]

    assert main(["setup-tools", "list", *common]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["supported_tools"][-3] == "memprocfs"
    assert listed["sources"]["memprocfs"] == {"release_url": "https://github.com/ufrisk/MemProcFS/releases"}
    [record] = listed["pinned"]["memprocfs"]
    assert (record["url"], len(record["sha256"])) == (_URLS[record["name"]], 64)


# ---------------------------------------------------------------------------
# MPF-025, MPF-027: the OS libraries (ADR-0210, ADR-0230)
# ---------------------------------------------------------------------------


def test_a_host_that_can_load_the_libraries_installs_and_the_sonames_are_what_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader
) -> None:
    setup = _Setup(tmp_path, monkeypatch)

    setup.install()

    assert loader.loaded == ["libusb-1.0.so.0", "libcrypto.so.3", "libssl.so.3"]
    assert len(setup.uv.created) == 1


@pytest.mark.parametrize(
    ("missing", "code", "package"),
    [
        ({"libusb-1.0.so.0"}, "E_SETUP_LIBUSB_NOT_FOUND", "libusb-1.0-0"),
        ({"libcrypto.so.3"}, "E_SETUP_LIBCRYPTO_NOT_FOUND", "libssl3t64"),
        ({"libssl.so.3"}, "E_SETUP_LIBCRYPTO_NOT_FOUND", "cannot load libssl.so.3."),
        ({"libcrypto.so.3", "libssl.so.3"}, "E_SETUP_LIBCRYPTO_NOT_FOUND", "cannot load libcrypto.so.3, libssl.so.3."),
    ],
)
def test_a_host_that_cannot_load_one_library_is_stopped_before_anything_is_fetched_or_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader, missing: set[str], code: str, package: str
) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    loader.missing = missing

    for action in ("install", "update"):
        with pytest.raises(RuntimeError, match=rf"^{code}") as raised:
            getattr(setup.handler, action)(tools_root=setup.tools_root, config_path=setup.config_path)

        assert package in str(raised.value)

    assert setup.uv.created == []
    assert setup.upstream.requests == []
    assert not setup.tools_root.exists()
    assert not setup.config_path.exists()


def test_a_host_that_cannot_load_either_library_lists_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader) -> None:
    setup = _Setup(tmp_path, monkeypatch)
    loader.missing = {"libusb-1.0.so.0", "libcrypto.so.3"}

    with pytest.raises(RuntimeError, match=r"^E_SETUP_OS_PACKAGES_MISSING: 2 ") as raised:
        setup.install()

    message = str(raised.value)
    assert "- E_SETUP_LIBUSB_NOT_FOUND" in message
    assert "- E_SETUP_LIBCRYPTO_NOT_FOUND" in message
    assert setup.uv.created == []


def test_the_os_check_comes_before_the_lock_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader) -> None:
    setup = _Setup(tmp_path, monkeypatch, pinned=False)
    loader.missing = {"libusb-1.0.so.0"}

    with pytest.raises(RuntimeError, match=r"^E_SETUP_LIBUSB_NOT_FOUND"):
        setup.install()


def test_windows_and_unsupported_hosts_do_not_look_for_the_libraries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loader: FakeLoader) -> None:
    setup = _Setup(tmp_path, monkeypatch, key="windows-x64")
    loader.missing = {"libusb-1.0.so.0", "libcrypto.so.3"}

    setup.install()

    assert loader.loaded == []
    assert len(setup.uv.created) == 1
    (tmp_path / "other").mkdir()
    assert _Setup(tmp_path / "other", monkeypatch, machine="aarch64").handler.os_requirement_problems() == []
    assert loader.loaded == []
