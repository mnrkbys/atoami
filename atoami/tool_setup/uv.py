# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Running ``uv`` for the Volatility 3 pin and install (docs/design/05-configuration.md「uvの前提」, ADR-0045).

``uv`` is a prerequisite the operator installs, not a dependency of this project. It is found
through ``UV`` and then ``PATH``, run without reading any configuration file, and always told
which Python it is working for, so nothing about the working directory changes what it does.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final

from atoami.tool_setup.base import emit_setup_log
from atoami.tool_setup.requirements import TOOL_LABELS

#: The platforms Volatility 3 is pinned for, as ``uv`` names them: Windows x64, Linux x86_64 and aarch64.
PIN_PLATFORMS: Final = ("x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")

#: The one platform whose lack of wheels does not stop a pin: speakeasy's Unicorn may not publish for it (the file then says so and install refuses it).
OPTIONAL_PLATFORM: Final = "aarch64-unknown-linux-gnu"

#: The Python versions the project supports (``requires-python`` in pyproject.toml, which a test keeps this in step with).
PYTHON_VERSIONS: Final = ("3.13",)

if TYPE_CHECKING:
    from atoami.tool_setup.base import ToolName

_COMMON = ("--no-config", "--no-progress", "--color", "never")

_UV_NOT_FOUND = (
    "E_SETUP_UV_NOT_FOUND: uv is needed to pin and install Volatility 3 and speakeasy, and to make MemProcFS's venv, and was found neither in the UV "
    "environment variable nor on PATH. Install it from https://docs.astral.sh/uv/ and run the command again."
)


def find_uv() -> str:
    """The ``uv`` to run: ``UV`` when it names a file, else the one on ``PATH``, else ``E_SETUP_UV_NOT_FOUND``."""
    configured = os.environ.get("UV")
    if configured and Path(configured).is_file():
        return configured
    if (found := shutil.which("uv")) is not None:
        return found
    raise RuntimeError(_UV_NOT_FOUND)


def _run(uv: str, arguments: list[str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- argv list, shell=False
        [uv, *arguments],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        input=stdin,
    )


def _detail(completed: subprocess.CompletedProcess[str]) -> str:
    return (completed.stderr or "").strip() or (completed.stdout or "").strip() or "unknown error"


def compile_requirements(uv: str, specs: list[str], *, without: list[str] | None = None) -> str:
    """Resolve ``specs`` and everything they need into one hashed requirements text, wheels only.

    ``--universal`` writes a single file for every platform (with environment markers where
    versions differ), ``--only-binary :all:`` refuses a package that has no wheel, and the
    spec list goes in on standard input so no input file's path leaks into the output.

    ``without`` names packages taken out of the resolution by an override whose marker no
    environment satisfies, so that a package with no wheel (speakeasy's ``lznt1``) neither
    fails the resolution nor is built to resolve it; the caller pins it by another route.
    """
    with tempfile.TemporaryDirectory(prefix="atoami-pin-override-") as temp_dir:
        override: list[str] = []
        if without:
            path = Path(temp_dir) / "override.txt"
            path.write_text("".join(f'{name}; python_version < "0"\n' for name in without), encoding="utf-8", newline="\n")
            override = ["--override", str(path)]
        completed = _compile(uv, specs, override)
    if completed.returncode != 0:
        msg = f"E_SETUP_DOWNLOAD_FAILED: uv could not resolve {', '.join(specs)} to wheels: {_detail(completed)}"
        raise RuntimeError(msg)
    return completed.stdout


def _compile(uv: str, specs: list[str], override: list[str]) -> subprocess.CompletedProcess[str]:
    return _run(
        uv,
        [
            "pip",
            "compile",
            *_COMMON,
            "--universal",
            "--generate-hashes",
            "--only-binary",
            ":all:",
            "--no-header",
            *override,
            "--python",
            sys.executable,
            "--python-version",
            PYTHON_VERSIONS[0],
            "-",
        ],
        stdin="\n".join(specs) + "\n",
    )


class NoWheelsError(RuntimeError):
    """``uv`` found no wheel of a package for the environment: a fact about the package, unlike a network error or a hash mismatch."""


#: What ``uv`` says when no wheel of a pinned version matches the environment.
_NO_WHEELS = ("has no wheels with a matching platform tag", "has no usable wheels")


def check_environment(uv: str, requirements: Path, *, platform: str, python_version: str, tool: ToolName = "volatility3") -> None:
    """Fail unless ``requirements`` installs from wheels alone for ``platform`` under ``python_version``.

    A dry-run of the very sync ``install`` performs, aimed at another platform and Python, so
    a file that passes here is a file every supported host can install from. ``--reinstall``
    makes the packages already in this interpreter's environment unable to stand in for a wheel
    that is missing for the target.
    """
    emit_setup_log(tool, f"pin: checking {platform}, Python {python_version}")
    completed = _run(
        uv,
        [
            "pip",
            "sync",
            *_COMMON,
            "--dry-run",
            "--python",
            sys.executable,
            "--python-platform",
            platform,
            "--python-version",
            python_version,
            "--reinstall",
            "--require-hashes",
            "--only-binary",
            ":all:",
            str(requirements),
        ],
    )
    if completed.returncode != 0:
        detail = _detail(completed)
        msg = (
            f"E_SETUP_DOWNLOAD_FAILED: the resolved {TOOL_LABELS[tool]} requirements cannot be installed from wheels alone on {platform} "
            f"with Python {python_version}: {detail}"
        )
        raise (NoWheelsError if any(text in detail for text in _NO_WHEELS) else RuntimeError)(msg)


def create_venv(uv: str, venv_dir: Path, *, tool: ToolName = "volatility3") -> None:
    """Create the venv with the Python that is running this command."""
    completed = _run(uv, ["venv", *_COMMON, "--allow-existing", "--python", sys.executable, str(venv_dir)])
    if completed.returncode != 0:
        msg = f"E_SETUP_INSTALL_FAILED: {tool} venv creation failed: {_detail(completed)}"
        raise RuntimeError(msg)


def remove_venv_without_python(venv_dir: Path, *, tool: ToolName = "volatility3") -> None:
    """Remove ``venv_dir`` when its Python cannot start because the one it was made from is gone (docs/design/11-entrypoints.md).

    Decided from the files, without running anything, so that a start stopped for a moment (antivirus software) rebuilds nothing.
    On Windows ``Scripts/python.exe`` stays and starts the one in ``home`` of ``pyvenv.cfg``; elsewhere ``bin/python`` is a link to it.
    """
    config = venv_dir / "pyvenv.cfg"
    if not config.is_file():
        return
    if (venv_dir / "Scripts" / "python.exe").exists():
        settings = (line.partition("=") for line in config.read_text(encoding="utf-8").splitlines())
        home = next((value.strip() for key, _, value in settings if key.strip() == "home"), None)
        if home is None or (Path(home) / "python.exe").exists():
            return
    elif (venv_dir / "bin" / "python").exists():
        return
    emit_setup_log(tool, f"the Python that {venv_dir} was made from is gone: making the venv again")
    shutil.rmtree(venv_dir)


def sync_venv(uv: str, venv_python: Path, requirements: bytes, *, source: Path, tool: ToolName = "volatility3") -> None:
    """Make the venv hold exactly ``requirements``: hashes checked, wheels only, anything else removed.

    ``requirements`` are the bytes that were validated, handed to ``uv`` on standard input
    rather than by path, so a file replaced after the check is not what gets installed;
    ``source`` is the configured path, named in the errors. ``--reinstall`` installs every
    package from its hashed wheel even when the same version is already there, so what a
    previous (unverified) install left behind is not trusted.

    A hash that does not match is ``E_SETUP_DIGEST_MISMATCH``, recognised by the "Hash
    mismatch" ``uv`` reports; any other failure is ``E_SETUP_INSTALL_FAILED``.
    """
    completed = _run(
        uv,
        ["pip", "sync", *_COMMON, "--python", str(venv_python), "--reinstall", "--require-hashes", "--only-binary", ":all:", "-"],
        stdin=requirements.decode("utf-8"),
    )
    if completed.returncode == 0:
        return
    detail = _detail(completed)
    if "hash mismatch" in detail.lower():
        msg = (
            f"E_SETUP_DIGEST_MISMATCH: {tool}: a package does not match the hashes in {source}: {detail}. "
            f"If upstream replaced a file on purpose, run `atoami setup-tools pin --tool {tool}` "
            "and review the change to the requirements file before committing it."
        )
        raise RuntimeError(msg)
    msg = f"E_SETUP_INSTALL_FAILED: {tool} uv pip sync failed: {detail}"
    raise RuntimeError(msg)


def installed_packages(uv: str, venv_python: Path, *, tool: ToolName = "volatility3") -> list[str]:
    """``name==version`` of every package the venv holds, as ``uv pip freeze`` reports them.

    What was installed for this environment: a requirements file that carries different
    versions for different environments installs one of them, and this says which.
    """
    completed = _run(uv, ["pip", "freeze", *_COMMON, "--python", str(venv_python)])
    if completed.returncode != 0:
        msg = f"E_SETUP_INSTALL_FAILED: {tool} could not list the installed packages: {_detail(completed)}"
        raise RuntimeError(msg)
    return sorted((line.strip() for line in completed.stdout.splitlines() if line.strip() and not line.startswith("#")), key=str.lower)


#: The uv this build step was checked with: ``--no-build-isolation-package`` with ``--require-hashes`` on a source distribution.
BUILD_STEP_UV_VERSION: Final = "0.13.5"


def build_from_source(  # noqa: PLR0913 -- the command's inputs: uv, the venv, the file's bytes, the packages, a cache and the names for the errors
    uv: str, venv_python: Path, requirements: bytes, *, names: list[str], cache_dir: Path, source: Path, tool: ToolName
) -> None:
    """Install ``names`` from their source distributions, hash-checked, built with the venv's own build backend.

    ``requirements`` holds only those packages. The build runs without isolation (an isolated
    build would fetch its build dependencies unpinned), and in ``cache_dir`` -- a new, empty
    cache -- because uv may otherwise reuse a wheel it built from the same sdist in some
    other build environment. ``--no-deps``: what each needs is already in the file.
    """
    completed = _run(
        uv,
        [
            "pip",
            "install",
            *_COMMON,
            "--python",
            str(venv_python),
            "--reinstall",
            "--require-hashes",
            "--no-deps",
            "--cache-dir",
            str(cache_dir),
            *[option for name in names for option in ("--no-binary", name, "--no-build-isolation-package", name)],
            "-r",
            "-",
        ],
        stdin=requirements.decode("utf-8"),
    )
    if completed.returncode == 0:
        return
    detail = _detail(completed)
    if "hash mismatch" in detail.lower():
        msg = (
            f"E_SETUP_DIGEST_MISMATCH: {tool}: a source distribution does not match the hash in {source}: {detail}. "
            f"If upstream replaced a file on purpose, review it and run `atoami setup-tools pin --tool {tool}`."
        )
        raise RuntimeError(msg)
    if "unexpected argument" in detail.lower() or "unrecognized" in detail.lower():
        msg = f"E_SETUP_INSTALL_FAILED: {tool} needs a uv that builds without isolation and checks hashes (checked with uv {BUILD_STEP_UV_VERSION}): {detail}"
        raise RuntimeError(msg)
    msg = f"E_SETUP_INSTALL_FAILED: {tool} could not build {', '.join(names)} from source: {detail}"
    raise RuntimeError(msg)


#: Prints the marker variables of the interpreter that runs it, as PEP 508 names them (what ``packaging``'s ``default_environment`` computes).
_MARKER_SCRIPT = """\
import json, os, platform, sys
def version(info):
    text = "{0.major}.{0.minor}.{0.micro}".format(info)
    return text + (info.releaselevel[0] + str(info.serial) if info.releaselevel != "final" else "")
implementation = sys.implementation
print(json.dumps({
    "implementation_name": implementation.name,
    "implementation_version": version(implementation.version),
    "os_name": os.name,
    "platform_machine": platform.machine(),
    "platform_release": platform.release(),
    "platform_system": platform.system(),
    "platform_version": platform.version(),
    "python_full_version": platform.python_version(),
    "platform_python_implementation": platform.python_implementation(),
    "python_version": ".".join(platform.python_version_tuple()[:2]),
    "sys_platform": sys.platform,
}))
"""


def marker_environment(venv_python: Path, *, tool: ToolName) -> dict[str, str]:
    """The environment-marker variables of the venv's own interpreter, which decide which of a file's markered requirements it installs."""
    completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
        [str(venv_python), "-I", "-c", _MARKER_SCRIPT],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        environment = json.loads(completed.stdout)
    except ValueError:
        environment = None
    if completed.returncode != 0 or not isinstance(environment, dict):
        msg = f"E_SETUP_INSTALL_FAILED: {tool} could not read the venv's interpreter: {(completed.stderr or completed.stdout).strip() or 'unknown error'}"
        raise RuntimeError(msg)
    return {str(key): str(value) for key, value in environment.items()}


def check_venv(uv: str, venv_python: Path, *, tool: ToolName) -> None:
    """Fail unless every package the venv holds has the dependencies it declares, installed (``uv pip check``)."""
    completed = _run(uv, ["pip", "check", *_COMMON, "--python", str(venv_python)])
    if completed.returncode != 0:
        msg = f"E_SETUP_INSTALL_FAILED: {tool}: the installed packages do not satisfy each other's requirements: {_detail(completed)}"
        raise RuntimeError(msg)
