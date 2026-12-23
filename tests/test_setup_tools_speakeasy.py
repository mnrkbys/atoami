# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""speakeasy from its requirements file: the pin, the two-step install and the one package built from source (14章 EMU-012, EMU-017).

``uv`` and PyPI are replaced (``FakeUv``, ``FakePypi``, or the subprocess and the index's JSON one level lower);
the guarantees only a real uv can give run in ``test_setup_tools_uv_real``.
"""

# ruff: noqa: S101

from __future__ import annotations

import hashlib
import io
import platform
import zipfile
from pathlib import Path

import pytest

from atoami.tool_setup import pypi
from atoami.tool_setup import uv as uv_module
from atoami.tool_setup.handlers.speakeasy import SpeakeasySetupHandler, mismatch_with_file
from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.pin import pin_tools
from atoami.tool_setup.requirements import (
    UNSUPPORTED_MARK,
    RequirementsSource,
    check_sdist_packages,
    load_requirements,
    parse_requirements,
    render_requirements,
    speakeasy_header,
)
from atoami.tool_setup.settings import SdistPackage, SetupToolsSettings, SpeakeasySettings, load_setup_tools_settings
from tests.setup_lock_support import FakePypi, FakeUv
from tests.test_setup_tools_volatility3 import _option, _Run, _tree

_REPO = Path(__file__).resolve().parent.parent
_SDIST_SHA256 = "fdc59b57d462003038d572b17e165aa3c8f91a33df68948a344969a2896bc2ea"
_PACKAGES = {"pefile": ("2024.8.26", 2), "setuptools": ("84.2.1", 2), "speakeasy-emulator": ("2.1.0", 1)}


def _digest(name: str, version: str, index: int = 0) -> str:
    return hashlib.sha256(f"{name}=={version}#{index}".encode()).hexdigest()


def _text(*, lznt1: tuple[str, str] | None = ("0.2", _SDIST_SHA256), without: tuple[str, ...] = (), extra: str = "") -> str:
    blocks = []
    for name, (version, count) in _PACKAGES.items():
        if name in without:
            continue
        hashes = [_digest(name, version, index) for index in range(count)]
        blocks.append(f"{name}=={version} \\\n" + " \\\n".join(f"    --hash=sha256:{item}" for item in hashes) + "\n")
    if lznt1 is not None:
        blocks.append(f"lznt1=={lznt1[0]} \\\n    --hash=sha256:{lznt1[1]}\n    # via speakeasy-emulator\n")
    return speakeasy_header(SpeakeasySettings().sdist_packages) + "".join(blocks) + extra


def _source(tmp_path: Path, text: str | None = None) -> RequirementsSource:
    path = tmp_path / "speakeasy-requirements.txt"
    path.write_text(_text() if text is None else text, encoding="utf-8")
    return RequirementsSource(path, "speakeasy")


def _handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str | None = None) -> tuple[SpeakeasySetupHandler, FakeUv, RequirementsSource]:
    uv = FakeUv(monkeypatch)
    source = _source(tmp_path, text)
    return SpeakeasySetupHandler(SetupToolsSettings(), source), uv, source


# ---------------------------------------------------------------------------
# The settings (design ch.5「speakeasy-requirements.txt」)
# ---------------------------------------------------------------------------


def test_the_repository_names_lznt1_0_2_and_its_reviewed_sdist_in_both_the_defaults_and_setup_tools_yaml() -> None:
    from_file = load_setup_tools_settings(_REPO / "config" / "setup-tools.yaml").speakeasy

    assert from_file == SpeakeasySettings()
    assert [item.model_dump() for item in from_file.sdist_packages] == [{"name": "lznt1", "version": "0.2", "sha256": _SDIST_SHA256}]
    assert from_file.pip_package == "speakeasy-emulator"


def test_setuptools_is_pinned_beside_the_package_whenever_something_is_built_from_source() -> None:
    assert SpeakeasySettings().requirement_specs() == ["speakeasy-emulator", "setuptools"]
    assert SpeakeasySettings(sdist_packages=[]).requirement_specs() == ["speakeasy-emulator"]


@pytest.mark.parametrize("sha256", ["abc", _SDIST_SHA256.upper(), "g" * 64])
def test_a_sdist_package_needs_a_lowercase_sha256(sha256: str) -> None:
    with pytest.raises(ValueError, match="sha256"):
        SdistPackage(name="lznt1", version="0.2", sha256=sha256)


# ---------------------------------------------------------------------------
# The file: which source distributions it may name (EMU-012, EMU-017)
# ---------------------------------------------------------------------------


def test_the_file_splits_into_the_wheels_and_the_one_package_built_from_source(tmp_path: Path) -> None:
    file = load_requirements(_source(tmp_path).path, "speakeasy")
    assert file is not None

    wheels, built = check_sdist_packages(file, SpeakeasySettings().sdist_packages)

    assert [item.name for item in wheels] == ["pefile", "setuptools", "speakeasy-emulator"]
    assert [(item.name, item.version, item.hashes) for item in built] == [("lznt1", "0.2", (_SDIST_SHA256,))]
    assert parse_requirements(render_requirements(built), tmp_path / "r.txt", "speakeasy") == tuple(built)


@pytest.mark.parametrize(
    ("lznt1", "without", "why"),
    [
        (("0.3", _SDIST_SHA256), (), "lznt1 must be"),
        (("0.2", "0" * 64), (), "lznt1 must be"),
        (("0.2", _SDIST_SHA256), ("setuptools",), "needs setuptools"),
    ],
    ids=["other-version", "other-hash", "no-build-backend"],
)
def test_a_source_package_that_is_not_the_reviewed_one_or_has_no_pinned_build_backend_is_refused(
    tmp_path: Path, lznt1: tuple[str, str], without: tuple[str, ...], why: str
) -> None:
    file = load_requirements(_source(tmp_path, _text(lznt1=lznt1, without=without)).path, "speakeasy")
    assert file is not None

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID") as raised:
        check_sdist_packages(file, SpeakeasySettings().sdist_packages)

    assert why in str(raised.value)


def test_a_second_hash_on_the_source_package_is_refused(tmp_path: Path) -> None:
    extra = _text().replace(f"--hash=sha256:{_SDIST_SHA256}", f"--hash=sha256:{_SDIST_SHA256} \\\n    --hash=sha256:{'1' * 64}")
    file = load_requirements(_source(tmp_path, extra).path, "speakeasy")
    assert file is not None

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        check_sdist_packages(file, SpeakeasySettings().sdist_packages)


def test_the_header_names_each_package_that_may_be_built_with_its_sdist_hash() -> None:
    header = speakeasy_header(SpeakeasySettings().sdist_packages)

    assert f"lznt1 0.2 (sdist SHA-256 {_SDIST_SHA256})" in header
    assert header.startswith("# Generated by `atoami setup-tools pin --tool speakeasy`")


def test_the_repositorys_requirements_file_is_one_install_accepts() -> None:
    """EMU-012: hashed, every package a wheel but lznt1, whose sdist is the reviewed one, with the build backend pinned beside it."""
    file = load_requirements(_REPO / "config" / "speakeasy-requirements.txt", "speakeasy")
    assert file is not None

    wheels, built = check_sdist_packages(file, SpeakeasySettings().sdist_packages)

    assert [item.name for item in built] == ["lznt1"]
    assert {"speakeasy-emulator", "unicorn", "setuptools"} <= {item.name for item in wheels}
    assert all(item.hashes for item in file.requirements)
    assert "lznt1 0.2" in file.raw.decode("utf-8")


def test_a_marker_is_evaluated_in_the_venvs_own_interpreter_not_the_one_running_the_command(tmp_path: Path) -> None:
    text = _text(
        extra="probe-dep==1.0 ; python_version < '3.13' \\\n    --hash=sha256:"
        + "3" * 64
        + "\nprobe-dep==2.0 ; python_version >= '3.13' \\\n    --hash=sha256:"
        + "4" * 64
        + "\n"
    )
    file = load_requirements(_source(tmp_path, text).path, "speakeasy")
    assert file is not None
    base = ["lznt1==0.2", "pefile==2024.8.26", "setuptools==84.2.1", "speakeasy-emulator==2.1.0"]
    old, new = {"python_version": "3.12"}, {"python_version": "3.13"}

    assert mismatch_with_file([*base, "probe-dep==1.0"], file, old) == []
    assert mismatch_with_file([*base, "probe-dep==2.0"], file, new) == []
    assert mismatch_with_file([*base, "probe-dep==2.0"], file, old) == ["missing probe-dep==1.0", "unexpected probe-dep==2.0"]


def test_a_marker_that_does_not_apply_here_is_not_expected_in_the_venv(tmp_path: Path) -> None:
    text = _text(extra='colorama==0.4.6 ; sys_platform == "never" \\\n    --hash=sha256:' + "2" * 64 + "\n")
    file = load_requirements(_source(tmp_path, text).path, "speakeasy")
    assert file is not None
    installed = ["lznt1==0.2", "pefile==2024.8.26", "setuptools==84.2.1", "speakeasy-emulator==2.1.0"]

    environment = {"sys_platform": "linux"}
    assert mismatch_with_file(installed, file, environment) == []
    assert mismatch_with_file([*installed, "extra-package==1.0"], file, environment) == ["unexpected extra-package==1.0"]
    assert mismatch_with_file(installed[1:], file, environment) == ["missing lznt1==0.2"]


# ---------------------------------------------------------------------------
# The install: two steps, then the file is checked against the venv (EMU-012, EMU-017)
# ---------------------------------------------------------------------------


def test_the_wheels_are_synced_first_and_the_source_package_is_built_from_a_new_empty_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uv, source = _handler(tmp_path, monkeypatch)
    config_path = tmp_path / "tools.yaml"

    result = handler.install(tools_root=tmp_path / "tools", config_path=config_path)

    [synced] = uv.synced_bytes
    assert b"lznt1" not in synced
    assert [item.name for item in parse_requirements(synced.decode(), source.path, "speakeasy")] == ["pefile", "setuptools", "speakeasy-emulator"]
    [(names, built, cache)] = uv.built
    assert names == ["lznt1"]
    assert parse_requirements(built.decode(), source.path, "speakeasy")[0].hashes == (_SDIST_SHA256,)
    assert not cache.exists(), "the cache of the build is removed with the install"
    assert result.installed_path == (tmp_path / "tools" / "speakeasy" / "venv" / "bin" / "speakeasy").as_posix()
    assert "speakeasy" in config_path.read_text(encoding="utf-8")
    assert "built_from_source=lznt1" in result.details
    assert result.sources is not None
    assert result.sources["requirements"] == source.path.as_posix()


def test_update_installs_the_same_way(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uv, _ = _handler(tmp_path, monkeypatch)

    handler.update(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert len(uv.synced) == 1
    assert len(uv.built) == 1


@pytest.mark.parametrize("action", ["install", "update"])
@pytest.mark.parametrize(
    "text",
    [_text(without=("setuptools",)), _text(lznt1=("0.3", _SDIST_SHA256)), _text(lznt1=("0.2", "0" * 64)), "speakeasy-emulator\n"],
    ids=["no-setuptools", "other-version", "other-hash", "unpinned"],
)
def test_a_file_that_is_refused_leaves_the_venv_and_tools_yaml_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, text: str) -> None:
    """EMU-017: the check comes before the venv is touched."""
    handler, uv, _ = _handler(tmp_path, monkeypatch, text)

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID"):
        getattr(handler, action)(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert uv.created == []
    assert uv.synced == []
    assert not (tmp_path / "tools").exists()
    assert not (tmp_path / "tools.yaml").exists()


def test_a_missing_file_is_not_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv = FakeUv(monkeypatch)
    handler = SpeakeasySetupHandler(SetupToolsSettings(), RequirementsSource(tmp_path / "absent.txt", "speakeasy"))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_NOT_PINNED.*setup-tools pin --tool speakeasy"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert uv.created == []


def test_a_venv_that_differs_from_the_file_after_both_steps_fails_and_is_put_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-017: the final ``uv pip freeze`` has to say what the file says."""
    handler, uv, _ = _handler(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()
    uv.installed = ["pefile==2024.8.26", "setuptools==84.2.1", "speakeasy-emulator==2.1.0", "stray==1.0"]

    with pytest.raises(
        RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: speakeasy: the venv does not match .*missing lznt1==0\.2; unexpected stray==1\.0"
    ):
        handler.update(tools_root=tools_root, config_path=config_path)

    assert _tree(tools_root) == before
    assert config_path.read_bytes() == config_before


def test_dependencies_that_are_not_all_installed_fail_the_install_and_put_the_previous_venv_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A matching ``uv pip freeze`` does not show that what each package requires is there: ``uv pip check`` says so."""
    handler, uv, _ = _handler(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)
    before, config_before = _tree(tools_root), config_path.read_bytes()
    uv.check_venv_error = "E_SETUP_INSTALL_FAILED: speakeasy: the installed packages do not satisfy each other's requirements: lznt1 is missing"

    with pytest.raises(RuntimeError, match="do not satisfy each other"):
        handler.update(tools_root=tools_root, config_path=config_path)

    assert _tree(tools_root) == before
    assert config_path.read_bytes() == config_before


def test_a_file_that_says_an_environment_has_no_wheels_is_refused_there_before_anything_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _text().replace("# See docs", f"{UNSUPPORTED_MARK} aarch64-unknown-linux-gnu\n# See docs")
    handler, uv, _ = _handler(tmp_path, monkeypatch, text)
    monkeypatch.setattr("atoami.tool_setup.handlers.speakeasy.host_platform", lambda: "aarch64-unknown-linux-gnu")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_UNSUPPORTED_PLATFORM: speakeasy cannot be installed on aarch64-unknown-linux-gnu"):
        handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")

    assert uv.created == []
    assert not (tmp_path / "tools").exists()
    monkeypatch.setattr("atoami.tool_setup.handlers.speakeasy.host_platform", lambda: "x86_64-unknown-linux-gnu")
    handler.install(tools_root=tmp_path / "tools", config_path=tmp_path / "tools.yaml")


def test_a_failed_build_puts_the_previous_venv_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, uv, _ = _handler(tmp_path, monkeypatch)
    tools_root = tmp_path / "tools"
    config_path = tmp_path / "tools.yaml"
    handler.install(tools_root=tools_root, config_path=config_path)
    before = _tree(tools_root)
    uv.build_error = "E_SETUP_INSTALL_FAILED: speakeasy could not build lznt1 from source: boom"

    with pytest.raises(RuntimeError, match="could not build lznt1"):
        handler.update(tools_root=tools_root, config_path=config_path)

    assert _tree(tools_root) == before


def test_list_and_dry_run_report_the_requirements_file_as_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handler, _, source = _handler(tmp_path, monkeypatch)

    pinned = handler.pinned_view()
    step = handler.plan_install()

    assert pinned is not None
    assert pinned.requirements == source.path.as_posix()
    assert "lznt1==0.2" in pinned.packages
    assert step.tool == "speakeasy"
    assert step.pinned is not None


# ---------------------------------------------------------------------------
# The pin (EMU-012, EMU-017)
# ---------------------------------------------------------------------------


def _pin(tmp_path: Path, *, check: bool = False, settings: SetupToolsSettings | None = None) -> tuple[object, Path]:
    path = tmp_path / "speakeasy-requirements.txt"
    report = pin_tools(
        ["speakeasy"],
        settings or SetupToolsSettings(),
        SetupLockSource(tmp_path / "setup-tools.lock.yaml"),
        RequirementsSource(tmp_path / "volatility3-requirements.txt"),
        check=check,
        speakeasy_source=RequirementsSource(path, "speakeasy"),
    )
    return report, path


def _fake_uv_body(uv: FakeUv) -> None:
    uv.body = _text(lznt1=None, without=())


def test_pin_resolves_the_wheels_without_the_source_package_and_writes_it_by_the_reviewed_version_and_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    pypi_fake = FakePypi(monkeypatch)

    report, path = _pin(tmp_path)

    assert uv.compiled_for == [["speakeasy-emulator", "setuptools"]]
    assert uv.compiled_without == [["lznt1"]]
    assert pypi_fake.fetched == ["lznt1"]
    written = load_requirements(path, "speakeasy")
    assert written is not None
    wheels, built = check_sdist_packages(written, SpeakeasySettings().sdist_packages)
    assert [(item.name, item.version, item.hashes) for item in built] == [("lznt1", "0.2", (_SDIST_SHA256,))]
    assert {item.name for item in wheels} == {"pefile", "setuptools", "speakeasy-emulator"}
    assert report.written is True  # type: ignore[attr-defined]
    assert {result.artifact: result.status for result in report.results}["lznt1"] == "added"  # type: ignore[attr-defined]


def test_the_environment_checks_install_the_file_without_the_package_built_from_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    FakePypi(monkeypatch)

    _pin(tmp_path)

    assert sorted(uv.checks) == sorted((platform, version) for platform in uv_module.PIN_PLATFORMS for version in uv_module.PYTHON_VERSIONS)
    assert all("lznt1==" not in text for text in uv.checked_text)
    assert all("speakeasy-emulator==2.1.0" in text for text in uv.checked_text)


def test_a_source_package_no_resolved_package_requires_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    fake = FakePypi(monkeypatch, required=False)

    _, path = _pin(tmp_path)

    assert "lznt1==" not in path.read_text(encoding="utf-8")
    assert fake.fetched == []


def test_a_requirement_that_excludes_the_reviewed_version_fails_the_pin_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-017: speakeasy asking for ``lznt1>=0.3`` is a new release to review, not something to pin around."""
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    FakePypi(monkeypatch, accepted=False)

    with pytest.raises(ValueError, match=r"^E_SETUP_CONFIG_INVALID: a resolved package requires lznt1 in a way that excludes the reviewed 0\.2"):
        _pin(tmp_path)

    assert not (tmp_path / "speakeasy-requirements.txt").exists()
    assert uv.checks == []


def test_an_environment_without_wheels_is_not_a_pin_failure_for_aarch64_only_and_the_file_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    FakePypi(monkeypatch)
    uv.fail_platforms = {"aarch64-unknown-linux-gnu"}

    _, path = _pin(tmp_path)

    written = load_requirements(path, "speakeasy")
    assert written is not None
    assert written.unsupported_environments == ("aarch64-unknown-linux-gnu",)
    assert [item.name for item in written.requirements][-1] == "lznt1"
    assert path.read_text(encoding="utf-8").count(UNSUPPORTED_MARK) == 1


@pytest.mark.parametrize("platform", ["x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu"])
def test_an_environment_without_wheels_other_than_aarch64_fails_the_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    FakePypi(monkeypatch)
    uv.fail_platforms = {platform}

    with pytest.raises(RuntimeError, match=rf"^E_SETUP_DOWNLOAD_FAILED: .* on {platform}"):
        _pin(tmp_path)

    assert not (tmp_path / "speakeasy-requirements.txt").exists()


def test_pin_check_writes_nothing_and_pinning_again_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    FakePypi(monkeypatch)

    report, path = _pin(tmp_path, check=True)
    assert report.changed is True  # type: ignore[attr-defined]
    assert not path.exists()

    _pin(tmp_path)
    first = path.read_bytes()
    again, _ = _pin(tmp_path)

    assert again.changed is False  # type: ignore[attr-defined]
    assert path.read_bytes() == first


def test_a_resolution_that_has_to_build_something_fails_the_pin_before_anything_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """EMU-017: uv is told wheels only, so a package without one is a resolution failure and not a build."""
    FakePypi(monkeypatch)
    _Run(monkeypatch, returncode=1, stderr="error: Because foo has no usable wheels")
    monkeypatch.setattr(uv_module, "find_uv", lambda: "uv")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: uv could not resolve speakeasy-emulator, setuptools to wheels"):
        _pin(tmp_path)

    assert not (tmp_path / "speakeasy-requirements.txt").exists()


def test_compile_takes_the_named_packages_out_of_the_resolution_with_an_override_that_never_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    class _Spy(_Run):
        def _run(self, command: list[str], **kwargs: object) -> object:
            seen.append(Path(_option(command, "--override")).read_text(encoding="utf-8"))
            return super()._run(command, **kwargs)  # type: ignore[arg-type]

    run = _Spy(monkeypatch, stdout="x==1 \\\n    --hash=sha256:" + "a" * 64 + "\n")

    uv_module.compile_requirements("uv", ["speakeasy-emulator"], without=["lznt1"])

    assert seen == ['lznt1; python_version < "0"\n']
    assert _option(run.calls[0][0], "--only-binary") == ":all:"


def test_compile_without_a_package_to_leave_out_passes_no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch, stdout="x==1 \\\n    --hash=sha256:" + "a" * 64 + "\n")

    uv_module.compile_requirements("uv", ["volatility3"])

    assert "--override" not in run.calls[0][0]


# ---------------------------------------------------------------------------
# What PyPI says (EMU-017)
# ---------------------------------------------------------------------------


class _Index:
    """Replaces the index: the simple API's listing of each package's files, their ``.metadata`` documents and wheels, and the release JSON."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, urls: list[dict[str, object]] | None = None) -> None:
        self.files: dict[str, list[dict[str, object]]] = {}
        self.bodies: dict[str, bytes] = {}
        self.urls = urls if urls is not None else []
        monkeypatch.setattr(pypi, "_release", lambda _name, _version: {"info": {"requires_dist": ["lznt1>=99"]}, "urls": self.urls})
        monkeypatch.setattr(pypi._download, "fetch_document_accepting", self._listing)  # noqa: SLF001
        monkeypatch.setattr(pypi._download, "fetch_bytes_verified", self._body)  # noqa: SLF001

    def add(self, name: str, metadata: str, *, as_metadata_file: bool = True) -> str:
        """A wheel of ``name`` whose METADATA is ``metadata``; returns its SHA-256, which the requirements file pins."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(f"{name}-1.0.dist-info/METADATA", metadata)
        wheel = buffer.getvalue()
        digest = hashlib.sha256(wheel).hexdigest()
        url = f"https://files.example/{len(self.bodies)}/{name}-1.0-py3-none-any.whl"
        entry: dict[str, object] = {"url": url, "filename": url.rsplit("/", maxsplit=1)[1], "hashes": {"sha256": digest}}
        self.bodies[url] = wheel
        if as_metadata_file:
            entry["core-metadata"] = {"sha256": hashlib.sha256(metadata.encode()).hexdigest()}
            self.bodies[f"{url}.metadata"] = metadata.encode()
        self.files.setdefault(name, []).append(entry)
        return digest

    def _listing(self, url: str, accept: str) -> dict[str, object]:
        assert accept == "application/vnd.pypi.simple.v1+json"
        return {"files": self.files.get(url.rstrip("/").rsplit("/", maxsplit=1)[1], [])}

    def _body(self, url: str, *, expected_sha256: str, tool: str) -> bytes:  # noqa: ARG002
        body = self.bodies[url]
        assert hashlib.sha256(body).hexdigest() == expected_sha256
        return body


def _metadata(*requires: str) -> str:
    return "Metadata-Version: 2.1\nName: x\nVersion: 1.0\n" + "".join(f"Requires-Dist: {item}\n" for item in requires)


_LZNT1 = SdistPackage(name="lznt1", version="0.2", sha256=_SDIST_SHA256)


def _resolved(name: str, digest: str) -> list[tuple[str, str, frozenset[str]]]:
    return [(name, "1.0", frozenset({digest}))]


def test_every_requirement_on_the_package_must_accept_the_reviewed_version(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _Index(monkeypatch)
    digest = index.add("speakeasy-emulator", _metadata("pefile>=2024", "lznt1>=0.2", 'pytest; extra == "dev"'))

    accepted, found = pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", digest))

    assert accepted is True
    assert found == ["speakeasy-emulator==1.0 requires lznt1>=0.2"]


@pytest.mark.parametrize("specifier", ["lznt1>=0.3", "lznt1==0.1", "lznt1<0.2"])
def test_a_requirement_that_excludes_the_version_is_reported(monkeypatch: pytest.MonkeyPatch, specifier: str) -> None:
    index = _Index(monkeypatch)
    digest = index.add("speakeasy-emulator", _metadata(specifier))

    accepted, _ = pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", digest))

    assert accepted is False


def test_the_metadata_of_the_pinned_file_decides_not_the_release_record_of_its_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """The release JSON of the version says ``lznt1>=99`` here; one pinned file requires ``>=0.2``, another (a different wheel of the same version) ``>=0.3``."""
    index = _Index(monkeypatch)
    good = index.add("speakeasy-emulator", _metadata("lznt1>=0.2"))
    other = index.add("speakeasy-emulator", _metadata("lznt1>=0.3"))

    assert pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", good))[0] is True
    assert pypi.accepted_by_every_requirement(_LZNT1, [("speakeasy-emulator", "1.0", frozenset({good, other}))])[0] is False


@pytest.mark.parametrize(
    ("line", "accepted"),
    [
        ('lznt1>=0.3; extra == "dev"', True),
        ('lznt1>=0.3; extra != "dev"', False),
        ('lznt1>=0.3; sys_platform == "win32" or extra == "dev"', False),
        ('lznt1>=0.3; python_version < "3.0"', True),
        ('lznt1>=0.3; platform_machine == "aarch64"', False),
    ],
    ids=["extra-only", "not-that-extra", "or-with-extra", "never-here", "one-platform"],
)
def test_a_marker_is_read_by_what_it_means_in_the_environments_the_pin_covers(monkeypatch: pytest.MonkeyPatch, line: str, *, accepted: bool) -> None:
    index = _Index(monkeypatch)
    digest = index.add("speakeasy-emulator", _metadata(line))

    assert pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", digest))[0] is accepted


def test_a_file_without_a_metadata_document_is_read_from_the_wheel_after_its_hash_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _Index(monkeypatch)
    digest = index.add("speakeasy-emulator", _metadata("lznt1>=0.3"), as_metadata_file=False)

    assert pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", digest))[0] is False


def test_the_hash_of_a_source_distribution_in_the_file_is_not_read_for_requirements(monkeypatch: pytest.MonkeyPatch) -> None:
    """uv lists the sdist's hash beside the wheels'; only the wheels are installed, so only they are read (a tarball is no wheel)."""
    index = _Index(monkeypatch)
    wheel = index.add("speakeasy-emulator", _metadata("lznt1>=0.2"))
    sdist = "5" * 64
    index.files["speakeasy-emulator"].append({"url": "https://files.example/s.tar.gz", "filename": "s.tar.gz", "hashes": {"sha256": sdist}})

    accepted, found = pypi.accepted_by_every_requirement(_LZNT1, [("speakeasy-emulator", "1.0", frozenset({wheel, sdist}))])

    assert accepted is True
    assert found == ["speakeasy-emulator==1.0 requires lznt1>=0.2"]


def test_a_pinned_hash_the_index_does_not_list_is_a_download_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    index = _Index(monkeypatch)
    index.add("speakeasy-emulator", _metadata("lznt1>=0.2"))

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: the index lists no file of speakeasy-emulator 1.0"):
        pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", "0" * 64))


def test_the_source_distribution_must_be_the_reviewed_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    served = b"not the reviewed sdist"
    _Index(monkeypatch, [{"packagetype": "sdist", "url": "https://files.example/lznt1-0.2.tar.gz"}])
    monkeypatch.setattr(pypi._download, "download_file", lambda _url, target: target.write_bytes(served))  # noqa: SLF001

    with pytest.raises(
        RuntimeError, match=rf"^E_SETUP_CONFIG_INVALID: .*has SHA-256 {hashlib.sha256(served).hexdigest()}, not the reviewed {_SDIST_SHA256}"
    ):
        pypi.download_sdist(_LZNT1, tmp_path / "sdist")

    pinned = SdistPackage(name="lznt1", version="0.2", sha256=hashlib.sha256(served).hexdigest())
    pypi.download_sdist(pinned, tmp_path / "again")


@pytest.mark.parametrize("urls", [[], [{"packagetype": "bdist_wheel", "url": "https://files.example/x.whl"}]])
def test_a_release_without_a_single_source_distribution_is_a_download_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, urls: list[dict[str, object]]
) -> None:
    _Index(monkeypatch, urls)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED"):
        pypi.download_sdist(_LZNT1, tmp_path / "sdist")


# ---------------------------------------------------------------------------
# The build step's command line (EMU-012)
# ---------------------------------------------------------------------------


def test_the_build_is_hash_checked_without_isolation_dependencies_or_the_users_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run = _Run(monkeypatch)

    uv_module.build_from_source(
        "uv",
        Path("venv/bin/python"),
        b"lznt1==0.2 --hash=sha256:" + _SDIST_SHA256.encode() + b"\n",
        names=["lznt1"],
        cache_dir=tmp_path / "c",
        source=Path("r.txt"),
        tool="speakeasy",
    )

    [(command, stdin)] = run.calls
    assert command[:3] == ["uv", "pip", "install"]
    for flag in ("--no-config", "--require-hashes", "--no-deps", "--reinstall"):
        assert flag in command
    assert _option(command, "--cache-dir") == str(tmp_path / "c")
    assert _option(command, "--no-binary") == "lznt1"
    assert _option(command, "--no-build-isolation-package") == "lznt1"
    assert "--only-binary" not in command
    assert command[-2:] == ["-r", "-"]
    assert stdin is not None
    assert stdin.startswith("lznt1==0.2")


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("error: Hash mismatch for `lznt1==0.2`\n Expected:\n sha256:aa\n Computed:\n sha256:bb", "E_SETUP_DIGEST_MISMATCH"),
        ("error: unexpected argument '--no-build-isolation-package' found", "E_SETUP_INSTALL_FAILED"),
        ("error: build failed", "E_SETUP_INSTALL_FAILED"),
    ],
    ids=["hash", "old-uv", "other"],
)
def test_a_failed_build_is_named_by_what_went_wrong(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stderr: str, code: str) -> None:
    _Run(monkeypatch, returncode=2, stderr=stderr)

    with pytest.raises(RuntimeError, match=rf"^{code}") as raised:
        uv_module.build_from_source("uv", Path("p"), b"x==1\n", names=["lznt1"], cache_dir=tmp_path, source=Path("r.txt"), tool="speakeasy")

    if "unexpected argument" in stderr:
        assert uv_module.BUILD_STEP_UV_VERSION in str(raised.value)


# ---------------------------------------------------------------------------
# What counts as "no wheel" and which markers can hold (review of the pin)
# ---------------------------------------------------------------------------


def test_only_a_missing_wheel_marks_aarch64_unsupported_and_any_other_failure_fails_the_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    uv = FakeUv(monkeypatch)
    _fake_uv_body(uv)
    FakePypi(monkeypatch)

    def _flaky(_uv: str, requirements: Path, *, platform: str, python_version: str, tool: str = "volatility3") -> None:  # noqa: ARG001
        if platform == "aarch64-unknown-linux-gnu":
            msg = "E_SETUP_DOWNLOAD_FAILED: the resolved speakeasy requirements cannot be installed ...: error: request timed out"
            raise RuntimeError(msg)

    monkeypatch.setattr(uv_module, "check_environment", _flaky)

    with pytest.raises(RuntimeError, match="timed out"):
        _pin(tmp_path)

    assert not (tmp_path / "speakeasy-requirements.txt").exists()


@pytest.mark.parametrize(
    ("stderr", "no_wheels"),
    [
        ("Because pywin32==312 has no wheels with a matching platform tag (e.g., `manylinux_2_28_aarch64`)", True),
        ("Because foo==1 has no usable wheels", True),
        ("error: Hash mismatch for `foo==1`", False),
        ("error: Failed to fetch: request timed out", False),
    ],
)
def test_uv_output_that_says_no_wheel_matches_is_told_from_other_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stderr: str, *, no_wheels: bool
) -> None:
    _Run(monkeypatch, returncode=1, stderr=stderr)

    with pytest.raises(RuntimeError) as raised:
        uv_module.check_environment("uv", tmp_path / "r.txt", platform="aarch64-unknown-linux-gnu", python_version="3.12", tool="speakeasy")

    assert isinstance(raised.value, uv_module.NoWheelsError) is no_wheels


@pytest.mark.parametrize(
    ("line", "accepted"),
    [
        ('lznt1>=0.3; python_full_version >= "3.13.1"', False),
        ('lznt1>=0.3; python_full_version >= "3.99.0"', True),
        (f'lznt1>=0.3; platform_release == "{platform.release()}"', False),
        ('lznt1>=0.3; platform_version >= "#1"', False),
        ('lznt1>=0.3; implementation_version < "3.12.5"', False),
    ],
    ids=["patch-bound", "beyond-supported", "this-hosts-release", "kernel-version", "implementation"],
)
def test_a_marker_bound_on_the_patch_version_holds_where_some_supported_release_satisfies_it(
    monkeypatch: pytest.MonkeyPatch, line: str, *, accepted: bool
) -> None:
    index = _Index(monkeypatch)
    digest = index.add("speakeasy-emulator", _metadata(line))

    assert pypi.accepted_by_every_requirement(_LZNT1, _resolved("speakeasy-emulator", digest))[0] is accepted


@pytest.mark.parametrize("pip_package", ["speakeasy-emulator[dev]"])
def test_a_requirement_that_selects_an_extra_is_refused_since_the_pin_reads_none(pip_package: str) -> None:
    with pytest.raises(ValueError, match="extra"):
        SpeakeasySettings(pip_package=pip_package)
    with pytest.raises(ValueError, match="extra"):
        SpeakeasySettings(extra_pip_packages=["foo[bar]"])
