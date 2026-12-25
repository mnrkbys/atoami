# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The guarantees uv itself has to keep, checked against a real ``uv`` (14章 STL-044, STL-046).

A command-line spy cannot show that a package already installed is replaced by its hashed
wheel, or that a missing wheel for another platform is noticed, so these run the real thing:
offline, with no index, a private cache and a few tiny wheels built here. They are skipped
when no ``uv`` is found.
"""

# ruff: noqa: S101

from __future__ import annotations

import base64
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import NamedTuple

import pytest

from atoami.tool_setup import uv as uv_module

_PLATFORM_ANY = "any"
_LINUX_X86_64 = "manylinux_2_17_x86_64"


def _find_uv() -> str | None:
    try:
        return uv_module.find_uv()
    except RuntimeError:
        return None


pytestmark = pytest.mark.skipif(_find_uv() is None, reason="needs uv (UV or PATH)")


def _record_hash(content: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()


def build_wheel(
    directory: Path, name: str, version: str, *, platform_tag: str = _PLATFORM_ANY, source: str = "VALUE = 'from the wheel'\n"
) -> tuple[Path, str]:
    """A pure-Python wheel of one module, tagged for ``platform_tag``; returns its path and SHA-256."""
    dist = f"{name}-{version}.dist-info"
    files = {
        f"{name}.py": source.encode(),
        f"{dist}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode(),
        f"{dist}/WHEEL": f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-{platform_tag}\n".encode(),
    }
    record = "".join(f"{path},{_record_hash(content)},{len(content)}\n" for path, content in files.items()) + f"{dist}/RECORD,,\n"
    wheel = directory / f"{name}-{version}-py3-none-{platform_tag}.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
        archive.writestr(f"{dist}/RECORD", record)
    return wheel, hashlib.sha256(wheel.read_bytes()).hexdigest()


def requirement(name: str, version: str, digest: str, marker: str = "") -> str:
    return f"{name}=={version}{' ; ' + marker if marker else ''} \\\n    --hash=sha256:{digest}\n"


class _Env(NamedTuple):
    uv: str
    wheels: Path
    tmp: Path


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Env:
    """Offline uv with no index, wheels from one local folder and a cache of its own."""
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_NO_INDEX", "1")
    monkeypatch.setenv("UV_FIND_LINKS", str(wheels))
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    uv = _find_uv()
    assert uv is not None
    return _Env(uv, wheels, tmp_path)


def _venv(env: _Env, name: str = "venv") -> tuple[Path, Path]:
    """A real venv made by the code under test, and its interpreter."""
    venv_dir = env.tmp / name
    uv_module.create_venv(env.uv, venv_dir)
    python = venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    assert python.is_file()
    return venv_dir, python


def _purelib(python: Path) -> Path:
    out = subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"], capture_output=True, text=True, check=True)  # noqa: S603
    return Path(out.stdout.strip())


def _preinstall(python: Path, name: str, version: str, module_source: str) -> Path:
    """Leave a package behind the way an earlier, unverified install would: metadata and a module, no hashed wheel."""
    purelib = _purelib(python)
    dist = purelib / f"{name}-{version}.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    (dist / "INSTALLER").write_text("pip\n", encoding="utf-8")
    (dist / "RECORD").write_text(f"{name}.py,,\n{dist.name}/METADATA,,\n{dist.name}/INSTALLER,,\n{dist.name}/RECORD,,\n", encoding="utf-8")
    module = purelib / f"{name}.py"
    module.write_text(module_source, encoding="utf-8")
    return module


# ---------------------------------------------------------------------------
# The sync installs from the hashed wheel, whatever is already there
# ---------------------------------------------------------------------------


def test_sync_installs_the_hashed_wheel_and_freeze_reports_it(env: _Env) -> None:
    _wheel, digest = build_wheel(env.wheels, "probe", "1.0.0")
    _venv_dir, python = _venv(env)

    uv_module.sync_venv(env.uv, python, requirement("probe", "1.0.0", digest).encode(), source=Path("req.txt"))

    assert (_purelib(python) / "probe.py").read_text(encoding="utf-8") == "VALUE = 'from the wheel'\n"
    assert uv_module.installed_packages(env.uv, python) == ["probe==1.0.0"]


def test_a_matching_version_that_is_already_installed_is_replaced_by_the_hashed_wheel(env: _Env) -> None:
    """STL-044: what an earlier install left under the same name and version is not trusted."""
    _wheel, digest = build_wheel(env.wheels, "probe", "1.0.0")
    _venv_dir, python = _venv(env)
    module = _preinstall(python, "probe", "1.0.0", "VALUE = 'unverified'\n")

    uv_module.sync_venv(env.uv, python, requirement("probe", "1.0.0", digest).encode(), source=Path("req.txt"))

    assert module.read_text(encoding="utf-8") == "VALUE = 'from the wheel'\n"


def test_a_matching_version_already_installed_does_not_excuse_a_hash_that_does_not_match(env: _Env) -> None:
    """STL-044: without a reinstall uv would see probe 1.0.0 in place, never look at the wheel, and report success."""
    build_wheel(env.wheels, "probe", "1.0.0")
    _venv_dir, python = _venv(env)
    _preinstall(python, "probe", "1.0.0", "VALUE = 'unverified'\n")
    wrong = "0" * 63 + "1"

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH") as raised:
        uv_module.sync_venv(env.uv, python, requirement("probe", "1.0.0", wrong).encode(), source=Path("req.txt"))

    assert "setup-tools pin --tool volatility3" in str(raised.value)


def test_an_installed_version_with_no_wheel_available_is_a_failure_not_a_success(env: _Env) -> None:
    """STL-044: the wheel is not in the folder at all; the package that is installed must not make the sync pass."""
    _venv_dir, python = _venv(env)
    _preinstall(python, "ghost", "1.0.0", "VALUE = 'unverified'\n")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED"):
        uv_module.sync_venv(env.uv, python, requirement("ghost", "1.0.0", "1" * 64).encode(), source=Path("req.txt"))


# ---------------------------------------------------------------------------
# The six-environment check cannot be satisfied by what is installed here
# ---------------------------------------------------------------------------


def test_the_environment_check_follows_the_wheels_platform_tag(env: _Env, tmp_path: Path) -> None:
    """STL-044: a wheel for Linux x86_64 only passes for Linux x86_64, and a missing one for another platform is found."""
    _wheel, digest = build_wheel(env.wheels, "probe", "1.0.0", platform_tag=_LINUX_X86_64)
    requirements = tmp_path / "req.txt"
    requirements.write_text(requirement("probe", "1.0.0", digest), encoding="utf-8")

    uv_module.check_environment(env.uv, requirements, platform="x86_64-unknown-linux-gnu", python_version="3.13")
    for platform in ("x86_64-pc-windows-msvc", "aarch64-unknown-linux-gnu"):
        with pytest.raises(RuntimeError, match=rf"^E_SETUP_DOWNLOAD_FAILED: .* on {platform} with Python 3\.13"):
            uv_module.check_environment(env.uv, requirements, platform=platform, python_version="3.13")


def test_a_package_installed_in_the_checking_environment_cannot_hide_a_missing_wheel(
    env: _Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """STL-044: the check reads the interpreter it runs under; probe 1.0.0 is installed there, and still the Windows wheel is missing."""
    _wheel, digest = build_wheel(env.wheels, "probe", "1.0.0", platform_tag=_LINUX_X86_64)
    _venv_dir, python = _venv(env, "checking")
    _preinstall(python, "probe", "1.0.0", "VALUE = 'installed'\n")
    monkeypatch.setattr(uv_module.sys, "executable", str(python))
    requirements = tmp_path / "req.txt"
    requirements.write_text(requirement("probe", "1.0.0", digest), encoding="utf-8")

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DOWNLOAD_FAILED: .* on x86_64-pc-windows-msvc"):
        uv_module.check_environment(env.uv, requirements, platform="x86_64-pc-windows-msvc", python_version="3.13")


# ---------------------------------------------------------------------------
# What is reported as installed is what this environment installed
# ---------------------------------------------------------------------------


def test_a_marker_dependent_requirement_installs_and_reports_only_the_active_version(env: _Env) -> None:
    """STL-046: two versions for two platforms in one file; the venv gets the one for this platform and says so."""
    _w1, windows_digest = build_wheel(env.wheels, "probe", "1.0.0")
    _w2, other_digest = build_wheel(env.wheels, "probe", "2.0.0")
    text = requirement("probe", "1.0.0", windows_digest, "sys_platform == 'win32'") + requirement(
        "probe", "2.0.0", other_digest, "sys_platform != 'win32'"
    )
    _venv_dir, python = _venv(env)

    uv_module.sync_venv(env.uv, python, text.encode(), source=Path("req.txt"))

    assert uv_module.installed_packages(env.uv, python) == ["probe==1.0.0" if sys.platform == "win32" else "probe==2.0.0"]


# ---------------------------------------------------------------------------
# The package built from its source distribution (EMU-017)
# ---------------------------------------------------------------------------

_BACKEND = """\
import base64, hashlib, os, zipfile


def get_requires_for_build_wheel(config_settings=None):
    return []


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    name = "lznt1-0.2-py3-none-any.whl"
    files = {
        "lznt1.py": ("VALUE = %r\\n" % os.environ.get("BUILD_MARK", "unset")).encode(),
        "lznt1-0.2.dist-info/METADATA": b"Metadata-Version: 2.1\\nName: lznt1\\nVersion: 0.2\\n",
        "lznt1-0.2.dist-info/WHEEL": b"Wheel-Version: 1.0\\nGenerator: test\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
    }
    record = "".join(
        "%s,sha256=%s,%d\\n" % (path, base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode(), len(data))
        for path, data in files.items()
    ) + "lznt1-0.2.dist-info/RECORD,,\\n"
    with zipfile.ZipFile(os.path.join(wheel_directory, name), "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
        archive.writestr("lznt1-0.2.dist-info/RECORD", record)
    return name
"""


def build_sdist(directory: Path) -> tuple[Path, str]:
    """A source distribution of ``lznt1`` 0.2 whose wheel says which ``BUILD_MARK`` it was built under; returns its path and SHA-256."""
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    files = {
        "pyproject.toml": b'[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n',
        "backend.py": _BACKEND.encode(),
        "PKG-INFO": b"Metadata-Version: 1.0\nName: lznt1\nVersion: 0.2\n",
    }
    sdist = directory / "lznt1-0.2.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for path, content in files.items():
            info = tarfile.TarInfo(f"lznt1-0.2/{path}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return sdist, hashlib.sha256(sdist.read_bytes()).hexdigest()


def _build(env: _Env, python: Path, digest: str, cache: Path) -> None:
    uv_module.build_from_source(
        env.uv, python, requirement("lznt1", "0.2", digest).encode(), names=["lznt1"], cache_dir=cache, source=Path("req.txt"), tool="speakeasy"
    )


def test_the_source_package_is_built_in_a_new_cache_so_a_wheel_built_elsewhere_from_the_same_sdist_is_not_reused(
    env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMU-017: uv would otherwise take the wheel it built from the same sdist for another environment out of its cache."""
    _sdist, digest = build_sdist(env.wheels)
    _a, python_a = _venv(env, "venv-a")
    _b, python_b = _venv(env, "venv-b")
    monkeypatch.setenv("BUILD_MARK", "elsewhere")
    _build(env, python_a, digest, env.tmp / "uv-cache")  # the operator's cache now holds a wheel of the sdist
    assert (_purelib(python_a) / "lznt1.py").read_text(encoding="utf-8") == "VALUE = 'elsewhere'\n"
    monkeypatch.setenv("BUILD_MARK", "here")

    _build(env, python_b, digest, env.tmp / "fresh-cache")

    assert (_purelib(python_b) / "lznt1.py").read_text(encoding="utf-8") == "VALUE = 'here'\n"


def test_the_source_package_is_checked_against_the_hash(env: _Env) -> None:
    build_sdist(env.wheels)
    _venv_dir, python = _venv(env)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_DIGEST_MISMATCH: speakeasy: a source distribution does not match") as raised:
        _build(env, python, "0" * 64, env.tmp / "cache")

    assert "setup-tools pin --tool speakeasy" in str(raised.value)
    assert not (_purelib(python) / "lznt1.py").exists()


def test_a_source_distribution_that_is_not_in_the_index_is_an_install_failure(env: _Env) -> None:
    _venv_dir, python = _venv(env)

    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: speakeasy could not build lznt1 from source"):
        _build(env, python, "1" * 64, env.tmp / "cache")


def test_a_venv_with_a_missing_dependency_fails_the_check_though_the_freeze_looks_right(env: _Env) -> None:
    """EMU-017: ``uv pip freeze`` lists what is there; only ``uv pip check`` says a declared dependency is not."""
    wheel, digest = build_wheel(env.wheels, "needy", "1.0.0")
    with zipfile.ZipFile(wheel) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["needy-1.0.0.dist-info/METADATA"] += b"Requires-Dist: absent-dep>=1\n"
    record = (
        "".join(f"{name},{_record_hash(data)},{len(data)}\n" for name, data in members.items() if not name.endswith("RECORD"))
        + "needy-1.0.0.dist-info/RECORD,,\n"
    )
    members["needy-1.0.0.dist-info/RECORD"] = record.encode()
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    _venv_dir, python = _venv(env)
    uv_module.sync_venv(env.uv, python, requirement("needy", "1.0.0", digest).encode(), source=Path("req.txt"), tool="speakeasy")

    assert uv_module.installed_packages(env.uv, python, tool="speakeasy") == ["needy==1.0.0"]
    with pytest.raises(RuntimeError, match=r"^E_SETUP_INSTALL_FAILED: speakeasy: the installed packages do not satisfy"):
        uv_module.check_venv(env.uv, python, tool="speakeasy")


def test_the_marker_variables_come_from_the_venvs_interpreter(env: _Env) -> None:
    _venv_dir, python = _venv(env)

    environment = uv_module.marker_environment(python, tool="speakeasy")

    assert environment["sys_platform"] == sys.platform
    assert environment["python_version"] == f"{sys.version_info.major}.{sys.version_info.minor}"
