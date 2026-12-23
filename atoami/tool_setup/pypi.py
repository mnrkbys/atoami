# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What ``setup-tools pin --tool speakeasy`` asks PyPI about the one package it builds from source (ADR-0200).

``pin`` resolves every other package to wheels with the package taken out of the resolution,
so two things the resolution would have shown are checked here: that what the resolved
packages require of it accepts the reviewed version, and that the source distribution the
index serves is the reviewed one.
"""

from __future__ import annotations

import io
import zipfile
from email.parser import Parser
from typing import TYPE_CHECKING, Final

from packaging.requirements import InvalidRequirement, Requirement

from atoami.tool_setup import _download, uv
from atoami.tool_setup.requirements import normalized_name

if TYPE_CHECKING:
    from pathlib import Path

    from packaging.markers import Marker

    from atoami.tool_setup.settings import SdistPackage

PYPI_INDEX_URL: Final = "https://pypi.org"
PYPI_JSON_URL: Final = f"{PYPI_INDEX_URL}/pypi"


def _release(name: str, version: str) -> dict[str, object]:
    return _download.fetch_json_document(f"{PYPI_JSON_URL}/{name}/{version}/json")


#: The marker variables of each environment the pin covers, as ``packaging`` names them: what a requirement's marker is evaluated against.
_ENVIRONMENTS: Final = {
    "x86_64-pc-windows-msvc": {"sys_platform": "win32", "os_name": "nt", "platform_system": "Windows", "platform_machine": "AMD64"},
    "x86_64-unknown-linux-gnu": {"sys_platform": "linux", "os_name": "posix", "platform_system": "Linux", "platform_machine": "x86_64"},
    "aarch64-unknown-linux-gnu": {"sys_platform": "linux", "os_name": "posix", "platform_system": "Linux", "platform_machine": "aarch64"},
}
_SIMPLE_JSON: Final = "application/vnd.pypi.simple.v1+json"


#: The patch versions a marker on ``python_full_version`` is tried with: a bound such as ``>= "3.13.1"`` holds in some of the supported releases.
_PATCH_VERSIONS: Final = range(100)


def pin_environments() -> list[dict[str, str]]:
    """Every environment ``pin`` covers (platform, Python minor and patch version), as the marker variables a requirement is evaluated against."""
    return [
        {
            **_ENVIRONMENTS[platform],
            "implementation_name": "cpython",
            "platform_python_implementation": "CPython",
            "platform_release": "",
            "platform_version": "",
            "python_version": python,
            "python_full_version": f"{python}.{patch}",
            "implementation_version": f"{python}.{patch}",
            "extra": "",
        }
        for platform in uv.PIN_PLATFORMS
        for python in uv.PYTHON_VERSIONS
        for patch in _PATCH_VERSIONS
    ]


def _wheel_metadata(wheel: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA") and name.count("/") == 1]
        if len(names) != 1:
            msg = "E_SETUP_DOWNLOAD_FAILED: a wheel the pin names has no single METADATA file"
            raise RuntimeError(msg)
        return archive.read(names[0]).decode("utf-8", errors="replace")


def metadata_of_pinned_files(name: str, version: str, hashes: frozenset[str]) -> list[str]:
    """The ``METADATA`` of each file of ``name`` ``version`` whose SHA-256 is one of ``hashes``: the very files the requirements file pins.

    The index lists each file with its hash (the simple API's JSON form); the metadata is read from the file's ``.metadata`` document
    (PEP 658) after its own hash is checked, or from the wheel, after the file's hash is. The version's release record is not used: the
    index keeps the first upload's metadata there, which a later file need not agree with.
    """
    listing = _download.fetch_document_accepting(f"{PYPI_INDEX_URL}/simple/{normalized_name(name)}/", _SIMPLE_JSON)
    listed = listing.get("files")
    files = [item for item in listed if isinstance(item, dict)] if isinstance(listed, list) else []
    found: dict[str, dict[str, object]] = {}
    for item in files:
        digests = item.get("hashes")
        digest = digests.get("sha256") if isinstance(digests, dict) else None
        if isinstance(digest, str) and digest in hashes and isinstance(item.get("url"), str):
            found[digest] = item
    missing = sorted(hashes - set(found))
    if missing:
        msg = f"E_SETUP_DOWNLOAD_FAILED: the index lists no file of {name} {version} with SHA-256 {', '.join(missing)}"
        raise RuntimeError(msg)
    # uv lists the source distributions' hashes too; only wheels are installed (``--only-binary``), so only they say what is required.
    wheels = {digest: item for digest, item in found.items() if str(item.get("filename", item["url"])).endswith(".whl")}
    texts = []
    for digest, item in sorted(wheels.items()):
        url = str(item["url"])
        core = item.get("core-metadata")
        core_digest = core.get("sha256") if isinstance(core, dict) else None
        if isinstance(core_digest, str):
            texts.append(
                _download.fetch_bytes_verified(f"{url}.metadata", expected_sha256=core_digest, tool="speakeasy").decode("utf-8", errors="replace")
            )
        else:
            texts.append(_wheel_metadata(_download.fetch_bytes_verified(url, expected_sha256=digest, tool="speakeasy")))
    return texts


#: Variables whose value in a supported environment is not known to the pin (the kernel's release and version string).
_UNKNOWABLE: Final = ("platform_release", "platform_version")


def _may_hold(marker: Marker, environments: list[dict[str, str]]) -> bool:
    """Whether ``marker`` can hold in some environment the pin covers: one that depends on a value the pin cannot know is taken to."""
    text = str(marker)
    return any(name in text for name in _UNKNOWABLE) or any(marker.evaluate(environment) for environment in environments)


def requirements_on(package: SdistPackage, resolved: list[tuple[str, str, frozenset[str]]]) -> list[str]:
    """What the resolved packages' pinned files require of ``package`` in at least one environment the pin covers, as ``Requires-Dist`` says.

    A marker is evaluated for each environment (the ``extra`` empty), so ``extra != "dev"`` or an ``or`` is read by what it means.
    """
    wanted = normalized_name(package.name)
    environments = pin_environments()
    found: list[str] = []
    for name, version, hashes in resolved:
        for text in metadata_of_pinned_files(name, version, hashes):
            for line in Parser().parsestr(text).get_all("Requires-Dist") or []:
                try:
                    requirement = Requirement(str(line))
                except InvalidRequirement:
                    continue
                applies = requirement.marker is None or _may_hold(requirement.marker, environments)
                entry = f"{name}=={version} requires {requirement}"
                if normalized_name(requirement.name) == wanted and applies and entry not in found:
                    found.append(entry)
    return found


def accepted_by_every_requirement(package: SdistPackage, resolved: list[tuple[str, str, frozenset[str]]]) -> tuple[bool, list[str]]:
    """Whether every requirement on ``package`` accepts its reviewed version, and the requirements found (none: not needed)."""
    found = requirements_on(package, resolved)
    for text in found:
        requirement = Requirement(text.split(" requires ", maxsplit=1)[1])
        if not requirement.specifier.contains(package.version, prereleases=True):
            return False, found
    return True, found


def download_sdist(package: SdistPackage, target: Path) -> None:
    """Fetch the source distribution of ``package`` into ``target`` and fail unless it is the reviewed one (SHA-256)."""
    urls = _release(package.name, package.version).get("urls")
    sdists = [item for item in urls if isinstance(item, dict) and item.get("packagetype") == "sdist"] if isinstance(urls, list) else []
    if len(sdists) != 1 or not isinstance(sdists[0].get("url"), str):
        msg = f"E_SETUP_DOWNLOAD_FAILED: {package.name} {package.version} has no single source distribution on the index"
        raise RuntimeError(msg)
    url = str(sdists[0]["url"])
    _download.download_file(url, target)
    actual = _download.sha256_of_file(target)
    if actual != package.sha256:
        msg = (
            f"E_SETUP_CONFIG_INVALID: the source distribution of {package.name} {package.version} at {url} has SHA-256 {actual}, "
            f"not the reviewed {package.sha256} (setup-tools.yaml speakeasy.sdist_packages)"
        )
        raise RuntimeError(msg)
