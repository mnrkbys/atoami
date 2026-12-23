# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The platform a setup run installs for, and the checks on a Linux executable it installs.

Hayabusa and evtx_dump publish one build per platform and architecture, and a handler
picks the one this host can run (docs/design/11-entrypoints.md「実行環境に応じた取得物」).
Windows keeps its x64 build whatever the architecture; Linux takes the gnu build for the
host's architecture (ADR-0029). eztools installs its .NET runtime for the same Linux
architectures (docs/design/11-entrypoints.md「実行環境による制約」).
"""

from __future__ import annotations

import platform as _platform
import stat
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from pathlib import Path

#: ``platform.machine()`` values -> the architecture the Linux builds are named for.
_LINUX_ARCHITECTURES = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}

_ELF_MAGIC = b"\x7fELF"


@dataclass(frozen=True)
class SetupTarget:
    """Windows, or Linux with the architecture its builds are named for."""

    os: Literal["windows", "linux"]
    #: ``x86_64`` or ``aarch64`` on Linux; not inspected on Windows.
    architecture: str | None = None


def setup_target(tool: str, *, platform: str | None = None, machine: str | None = None) -> SetupTarget:
    """Return what ``tool`` is installed for here, refusing a host no build of it runs on."""
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        return SetupTarget("windows")
    if platform == "linux":
        machine = _platform.machine() if machine is None else machine
        architecture = _LINUX_ARCHITECTURES.get(machine.lower())
        if architecture is None:
            msg = f"E_SETUP_NOT_IMPLEMENTED: {tool} install on Linux supports x86_64 and aarch64 only, not {machine!r}"
            raise RuntimeError(msg)
        return SetupTarget("linux", architecture)
    msg = f"E_SETUP_NOT_IMPLEMENTED: {tool} install supports Windows and Linux only, not {platform}"
    raise RuntimeError(msg)


def lock_key(target: SetupTarget) -> str:
    """The lock's artifact key for ``target`` (design ch.5「`setup-tools.lock.yaml`」)."""
    return "windows-x64" if target.os == "windows" else f"linux-{target.architecture}"


def unsupported_host_reason(tool: str, *, platform: str | None = None, machine: str | None = None) -> str | None:
    """``setup_target``'s refusal as a message, or None when a build of ``tool`` runs here.

    The handler's ``unavailable_reason``, so ``list`` reports the host under ``unavailable``
    by the same check ``install`` applies (docs/design/11-entrypoints.md「実行環境による制約」).
    """
    try:
        setup_target(tool, platform=platform, machine=machine)
    except RuntimeError as exc:
        return str(exc)
    return None


def prepare_linux_executable(path: Path, *, tool: str) -> None:
    """Check a downloaded Linux executable is an ELF file and give it its execute bits.

    ``zipfile`` does not restore permission bits, and Hayabusa's Linux zip stores its
    binary as 0644 in any case; a single-file download has none either.
    """
    with path.open("rb") as handle:
        magic = handle.read(len(_ELF_MAGIC))
    if magic != _ELF_MAGIC:
        msg = f"E_SETUP_INSTALL_FAILED: {tool} executable is not an ELF file: {path.name}"
        raise RuntimeError(msg)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
