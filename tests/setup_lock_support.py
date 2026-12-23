# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Test support for the setup lock: a lock built from the artifacts a test serves, and a fake network.

Nothing here touches the network. ``FakeUpstream`` replaces ``download_file`` so a test
serves bytes by URL, and ``pinned_source`` writes the lock that pins exactly those bytes.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from atoami.tool_setup.lock import SetupLockSource
from atoami.tool_setup.requirements import RequirementsSource

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

DOWNLOAD_FILE = "atoami.tool_setup._download.download_file"


def sha256_of(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class FakeUpstream:
    """The bytes each URL serves, and every URL that was asked for (in order)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        monkeypatch.setattr(DOWNLOAD_FILE, self._download)

    def _download(self, url: str, target_path: Path) -> None:
        self.requests.append(url)
        if url not in self.files:
            msg = f"E_SETUP_DOWNLOAD_FAILED: nothing is served at {url}"
            raise RuntimeError(msg)
        target_path.write_bytes(self.files[url])

    def serve(self, url: str, payload: bytes) -> str:
        """Serve ``payload`` at ``url`` and return its SHA-256, the value the lock pins."""
        self.files[url] = payload
        return sha256_of(payload)


def lock_text(tools: dict[str, dict[str, tuple[str | None, str, str | None]]]) -> str:
    """The lock file text for ``{tool: {key: (version, url, sha256)}}`` (an EZ Tools archive has no ``sha256``)."""
    document = {
        tool: {
            key: {field: value for field, value in {"version": version, "url": url, "sha256": digest}.items() if value is not None}
            for key, (version, url, digest) in artifacts.items()
        }
        for tool, artifacts in tools.items()
    }
    return yaml.safe_dump({"tools": document}, sort_keys=False)


def write_lock(path: Path, tools: dict[str, dict[str, tuple[str | None, str, str | None]]]) -> SetupLockSource:
    path.write_text(lock_text(tools), encoding="utf-8")
    return SetupLockSource(path)


def pinned_source(
    tmp_path: Path,
    upstream: FakeUpstream,
    tool: str,
    key: str,
    *,
    version: str,
    url: str,
    payload: bytes,
) -> SetupLockSource:
    """Serve ``payload`` at ``url`` and return a lock source that pins ``tool``'s ``key`` to it."""
    digest = upstream.serve(url, payload)
    return write_lock(tmp_path / "setup-tools.lock.yaml", {tool: {key: (version, url, digest)}})


# ---------------------------------------------------------------------------
# EZ Tools and the .NET runtime
# ---------------------------------------------------------------------------

EZ_BASE_URL = "https://download.ericzimmermanstools.com/net/"
EZ_TOOL_NAMES = ("RECmd", "LECmd", "JLECmd", "MFTECmd", "AmcacheParser", "PECmd")
DOTNET_RUNTIME_KEYS = {"linux-x86_64": "dotnet-linux-x86_64", "linux-aarch64": "dotnet-linux-aarch64"}

#: What each ``<Tool>.zip`` holds, as the real archives lay it out: RECmd in a folder, the rest at the root.
EZ_ZIP_MEMBERS = {
    "RECmd": [
        "RECmd/RECmd.exe",
        "RECmd/RECmd.dll",
        "RECmd/RECmd.runtimeconfig.json",
        "RECmd/Plugins/RegistryPlugin.A.dll",
        "RECmd/BatchExamples/DFIRBatch.reb",
    ],
    **{name: [f"{name}.exe", f"{name}.dll", f"{name}.runtimeconfig.json"] for name in EZ_TOOL_NAMES if name != "RECmd"},
}


def ez_zip(name: str, payload: bytes = b"v1", *, members: list[str] | None = None) -> bytes:
    """A ``<Tool>.zip`` whose members all hold ``payload`` (a directory entry for a name ending in ``/``)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as bundle:
        for member in EZ_ZIP_MEMBERS[name] if members is None else members:
            bundle.writestr(member, b"" if member.endswith("/") else payload)
    return buffer.getvalue()


def dotnet_tarball(version: str = "10.0.14", payload: bytes = b"v1", *, extra: list[tarfile.TarInfo] | None = None) -> bytes:
    """A runtime tarball laid out as Microsoft's is: ``dotnet``, ``host/fxr/<v>`` and ``shared/Microsoft.NETCore.App/<v>``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        for name, mode in (
            ("dotnet", 0o755),
            (f"host/fxr/{version}/libhostfxr.so", 0o644),
            (f"shared/Microsoft.NETCore.App/{version}/System.dll", 0o644),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            info.mode = mode
            bundle.addfile(info, io.BytesIO(payload))
        for info in extra or []:
            bundle.addfile(info, io.BytesIO(b"x" * info.size) if info.isfile() else None)
    return buffer.getvalue()


def dotnet_releases_document(version: str, tarballs: dict[str, tuple[str, bytes]]) -> dict[str, object]:
    """The channel's ``releases.json`` for ``version``: ``{rid: (url, content)}`` with Microsoft's SHA-512 of each content."""
    files = [
        {"name": f"dotnet-runtime-{rid}.tar.gz", "rid": rid, "url": url, "hash": hashlib.sha512(content).hexdigest()}
        for rid, (url, content) in tarballs.items()
    ]
    return {"latest-runtime": version, "releases": [{"runtime": {"version": version, "files": files}}]}


def eztools_lock(
    tmp_path: Path,
    upstream: FakeUpstream,
    *,
    payload: bytes = b"v1",
    version: str = "10.0.14",
    omit: tuple[str, ...] = (),
    unsigned_files: dict[str, dict[str, str]] | None = None,
) -> SetupLockSource:
    """Serve every EZ Tools zip (named by URL alone, as the lock does) and pin both Linux runtimes (``omit`` leaves named keys out of the lock).

    ``unsigned_files`` is the pinned ``{<Tool>: {path: sha256}}`` of the zips that hold unsigned code.
    """
    entries: dict[str, tuple[str | None, str, str | None]] = {}
    for name in EZ_TOOL_NAMES:
        url = f"{EZ_BASE_URL}{name}.zip"
        upstream.serve(url, ez_zip(name, payload))
        entries[name] = (None, url, None)
    for environment, key in DOTNET_RUNTIME_KEYS.items():
        arch = "x64" if environment == "linux-x86_64" else "arm64"
        url = f"https://example.invalid/dotnet-runtime-{version}-linux-{arch}.tar.gz"
        entries[key] = (version, url, upstream.serve(url, dotnet_tarball(version, payload)))
    source = write_lock(tmp_path / "setup-tools.lock.yaml", {"eztools": {key: value for key, value in entries.items() if key not in omit}})
    if unsigned_files:
        document = yaml.safe_load(source.path.read_text(encoding="utf-8"))
        for name, pins in unsigned_files.items():
            document["tools"]["eztools"][name]["unsigned_files"] = pins
        source.path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        source = SetupLockSource(source.path)
    return source


# ---------------------------------------------------------------------------
# Volatility 3: the requirements file and uv
# ---------------------------------------------------------------------------

#: A small stand-in for what ``uv pip compile`` writes for Volatility 3: name -> (version, hash count).
VOLATILITY3_PACKAGES = {"pefile": ("2024.8.26", 2), "volatility3": ("2.28.2", 2)}


def requirements_text(packages: dict[str, tuple[str, int]] | None = None, *, header: str = "# generated\n") -> str:
    """A hashed requirements file in the form uv writes it: one block per package, hashes derived from name and version."""
    blocks = []
    for name, (version, hash_count) in (VOLATILITY3_PACKAGES if packages is None else packages).items():
        hashes = [hashlib.sha256(f"{name}=={version}#{index}".encode()).hexdigest() for index in range(hash_count)]
        lines = [
            f"{name}=={version} \\",
            *[f"    --hash=sha256:{digest}" + (" \\" if index < len(hashes) - 1 else "") for index, digest in enumerate(hashes)],
        ]
        blocks.append("\n".join([*lines, "    # via volatility3"]) if name != "volatility3" else "\n".join(lines))
    return header + "\n".join(blocks) + "\n"


def write_requirements_file(path: Path, packages: dict[str, tuple[str, int]] | None = None) -> RequirementsSource:
    path.write_text(requirements_text(packages), encoding="utf-8")
    return RequirementsSource(path)


class FakeUv:
    """Replaces the uv module's entry points: what compile returns, every environment check, venv creation and sync."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from atoami.tool_setup import uv as uv_module  # noqa: PLC0415

        self._uv_module = uv_module
        self.body = requirements_text(header="")
        self.compiled_for: list[list[str]] = []
        self.checks: list[tuple[str, str]] = []
        self.created: list[Path] = []
        self.synced: list[tuple[Path, Path]] = []
        self.synced_bytes: list[bytes] = []
        #: What ``uv pip freeze`` reports after a sync; by default the requirements without a marker.
        self.installed: list[str] | None = None
        #: Called with the venv directory while the venv is being created (to change the file under the run's feet).
        self.on_create: Callable[[Path], None] | None = None
        self.fail_check: tuple[str, str] | None = None
        #: Platforms every check of which fails (no wheel for them).
        self.fail_platforms: set[str] = set()
        self.sync_error: str | None = None
        self.sync_leaves: Callable[[Path], None] | None = None
        monkeypatch.setattr(uv_module, "find_uv", lambda: "uv-fake")
        monkeypatch.setattr(uv_module, "compile_requirements", self._compile)
        monkeypatch.setattr(uv_module, "check_environment", self._check)
        self.built: list[tuple[list[str], bytes, Path]] = []
        self.build_error: str | None = None
        #: What ``compile`` was asked to leave out of the resolution, per call.
        self.compiled_without: list[list[str] | None] = []
        #: The text each environment check was handed (speakeasy: the file without the packages built from source).
        self.checked_text: list[str] = []
        monkeypatch.setattr(uv_module, "build_from_source", self._build)
        monkeypatch.setattr("atoami.tool_setup.handlers.memprocfs.find_uv", lambda: "uv-fake")
        monkeypatch.setattr("atoami.tool_setup.handlers.memprocfs.create_venv", self._create)
        for module in (
            "atoami.tool_setup.handlers.volatility3",
            "atoami.tool_setup.handlers.speakeasy",
        ):
            monkeypatch.setattr(f"{module}.find_uv", lambda: "uv-fake")
            monkeypatch.setattr(f"{module}.create_venv", self._create)
            monkeypatch.setattr(f"{module}.sync_venv", self._sync)
            monkeypatch.setattr(f"{module}.installed_packages", self._installed)
        monkeypatch.setattr("atoami.tool_setup.handlers.speakeasy.build_from_source", self._build)
        #: ``uv pip check``'s verdict: an error text makes it fail; the marker variables the venv's interpreter reports.
        self.check_venv_error: str | None = None
        self.environment: dict[str, str] | None = None
        monkeypatch.setattr("atoami.tool_setup.handlers.speakeasy.check_venv", self._check_venv)
        monkeypatch.setattr("atoami.tool_setup.handlers.speakeasy.marker_environment", self._marker_environment)

    def _compile(self, _uv: str, specs: list[str], *, without: list[str] | None = None) -> str:
        self.compiled_for.append(list(specs))
        self.compiled_without.append(None if without is None else list(without))
        return self.body

    def _check(self, _uv: str, requirements: Path, *, platform: str, python_version: str, tool: str = "volatility3") -> None:
        assert requirements.is_file()
        self.checks.append((platform, python_version))
        self.checked_text.append(requirements.read_text(encoding="utf-8"))
        if self.fail_check == (platform, python_version) or platform in self.fail_platforms:
            label = {"volatility3": "Volatility 3", "speakeasy": "speakeasy", "memprocfs": "MemProcFS"}[tool]
            msg = f"E_SETUP_DOWNLOAD_FAILED: the resolved {label} requirements cannot be installed from wheels alone on {platform} with Python {python_version}: foo has no wheels with a matching platform tag"
            raise self._uv_module.NoWheelsError(msg)

    def _check_venv(self, _uv: str, _venv_python: Path, *, tool: str) -> None:  # noqa: ARG002
        if self.check_venv_error is not None:
            raise RuntimeError(self.check_venv_error)

    def _marker_environment(self, _venv_python: Path, *, tool: str) -> dict[str, str]:  # noqa: ARG002
        from packaging.markers import default_environment  # noqa: PLC0415

        return self.environment if self.environment is not None else {key: str(value) for key, value in default_environment().items()}

    def _build(self, _uv: str, venv_python: Path, requirements: bytes, *, names: list[str], cache_dir: Path, source: Path, tool: str) -> None:
        assert cache_dir.is_dir()
        assert not any(cache_dir.iterdir()), "the build must get a new, empty cache"
        self.built.append((names, requirements, cache_dir))
        if self.build_error is not None:
            raise RuntimeError(self.build_error)
        (venv_python.parent.parent / "built").write_text(",".join(names), encoding="utf-8")

    def _create(self, _uv: str, venv_dir: Path, *, tool: str = "volatility3") -> None:
        self.created.append(venv_dir)
        (venv_dir / "bin").mkdir(parents=True, exist_ok=True)
        (venv_dir / "bin" / "python").write_text("python", encoding="utf-8")
        (venv_dir / "pyvenv.cfg").write_text(f"home = {venv_dir}\n", encoding="utf-8")
        if self.on_create is not None:
            self.on_create(venv_dir)

    def _installed(self, _uv: str, _venv_python: Path, *, tool: str = "volatility3") -> list[str]:  # noqa: ARG002 -- the real one names the tool in its errors
        if self.installed is not None:
            return self.installed
        from atoami.tool_setup.requirements import parse_requirements  # noqa: PLC0415

        text = self.synced_bytes[-1].decode("utf-8") + "".join(item[1].decode("utf-8") for item in self.built[-1:])
        requirements = parse_requirements(text, Path("fake"))
        return sorted(f"{item.name}=={item.version}" for item in requirements if not item.marker)

    def _sync(self, _uv: str, venv_python: Path, requirements: bytes, *, source: Path, tool: str = "volatility3") -> None:
        self.synced.append((venv_python, source))
        self.synced_bytes.append(requirements)
        venv_dir = venv_python.parent.parent
        if self.sync_leaves is not None:
            self.sync_leaves(venv_dir)
        if self.sync_error is not None:
            raise RuntimeError(self.sync_error)
        (venv_dir / "bin" / ("vol" if tool == "volatility3" else tool)).write_text(
            "#!vol" if tool == "volatility3" else f"#!{tool}", encoding="utf-8"
        )


class FakePypi:
    """Replaces what ``pin`` asks PyPI about the package built from source: what requires it, and its source distribution."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, required: bool = True, accepted: bool = True) -> None:
        from atoami.tool_setup import pypi  # noqa: PLC0415

        self.required = required
        self.accepted = accepted
        self.fetched: list[str] = []
        monkeypatch.setattr(pypi, "accepted_by_every_requirement", self._accepted)
        monkeypatch.setattr(pypi, "download_sdist", self._download)

    def _accepted(self, package: object, resolved: list[tuple[str, str, frozenset[str]]]) -> tuple[bool, list[str]]:  # noqa: ARG002
        found = ["speakeasy-emulator==2.1.0 requires lznt1>=0.2"] if self.required else []
        return self.accepted, found

    def _download(self, package: object, target: Path) -> None:
        self.fetched.append(str(getattr(package, "name", "")))
        target.write_bytes(b"sdist")
