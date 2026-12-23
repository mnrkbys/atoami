# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The sample rule set shipped in ``config/yara-rules/`` (docs/design/14-quality-and-ops.md 14.56 YRS-018, ADR-0172).

The inputs are built here from a few bytes: a minimal PE (a DOS header and stub, a PE header with the section names given), text
and UTF-16LE text. No real executable is committed. The tests that run ``yr`` use the one the lock pins, and skip where there is none.
"""

from __future__ import annotations

import base64
import contextlib
import shutil
import struct
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, load_tool_path
from atoami.mcp.adhoc_memory import available_rule_sets
from atoami.mcp.adhoc_tools import LIST_ADHOC_TOOLS_TOOL
from atoami.runners.files import yara_rule_sets
from atoami.tool_setup.lock import load_setup_lock
from tests.mcp_harness import REPO_ROOT, make_context

if TYPE_CHECKING:
    from atoami.mcp.context import McpContext

SAMPLE = REPO_ROOT / "config" / "yara-rules" / "sample.yar"
LOCK = REPO_ROOT / "config" / "setup-tools.lock.yaml"

#: The text the DOS stub of every PE carries at offset 0x4E, which is what the first sample rule looks for.
_DOS_MESSAGE = b"This program cannot be run in DOS mode.\r\r\n$"
_DOS_CODE = bytes([0x0E, 0x1F, 0xBA, 0x0E, 0x00, 0xB4, 0x09, 0xCD, 0x21, 0xB8, 0x01, 0x4C, 0xCD, 0x21])
_E_LFANEW = 0x80
_SECTION_SIZE = 0x200


def minimal_pe(section_names: tuple[bytes, ...] = (b".text",), *, prefix: bytes = b"") -> bytes:
    """A PE32 image ``yr``'s ``pe`` module reads: a DOS header and stub, the headers, a section table and one raw block per section.

    ``prefix`` is what comes before the ``MZ``: bytes in front of it make the image start after offset 0.
    """
    # The header fields a linker writes (bytes on the last page, pages, header paragraphs, ...): the Base64 of its start is the one rule 3 looks for.
    dos = bytearray(b"MZ" + bytes(62))
    struct.pack_into("<HHHHHHHH", dos, 2, 0x90, 3, 0, 4, 0, 0xFFFF, 0, 0xB8)
    struct.pack_into("<H", dos, 0x18, 0x40)
    struct.pack_into("<I", dos, 0x3C, _E_LFANEW)
    header = (bytes(dos) + _DOS_CODE + _DOS_MESSAGE).ljust(_E_LFANEW, b"\0")
    count = len(section_names)
    coff = struct.pack("<HHIIIHH", 0x14C, count, 0, 0, 0, 0xE0, 0x102)
    optional = struct.pack(
        "<HBBIIIIIIIIIHHHHHHIIIIHHIIIIII",
        0x10B, 2, 0, _SECTION_SIZE, _SECTION_SIZE, 0, 0x1000, 0x1000, 0x2000, 0x400000, 0x1000, _SECTION_SIZE,  # noqa: E501
        4, 0, 0, 0, 4, 0,  # noqa: E501
        0, 0x1000 * (count + 1), _SECTION_SIZE, 0, 3, 0, 0x100000, 0x1000, 0x100000, 0x1000, 0, 16,  # noqa: E501
    ) + bytes(16 * 8)  # fmt: skip
    table = b"".join(
        struct.pack("<8sIIIIIIHHI", name, _SECTION_SIZE, 0x1000 * (index + 1), _SECTION_SIZE, _SECTION_SIZE * (index + 1), 0, 0, 0, 0, 0x60000020)
        for index, name in enumerate(section_names)
    )
    image = (header + b"PE\0\0" + coff + optional + table).ljust(_SECTION_SIZE, b"\0") + bytes(_SECTION_SIZE * count)
    return prefix + image


#: PowerShell's own text for an encoded command: the Base64 of UTF-16LE text, long enough for the rule's 40 characters.
_ENCODED = base64.b64encode("Write-Output hello; Start-Sleep 1; Get-Process | Out-Null".encode("utf-16-le")).decode("ascii")
_COMMAND_LINE = rf"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -enc {_ENCODED}"
_B64_PE_HEAD = base64.b64encode(minimal_pe()[:48]).decode("ascii")

#: name -> (the file's bytes, the rules that must match it and no other)
CASES: dict[str, tuple[bytes, set[str]]] = {
    "embedded.bin": (minimal_pe(prefix=bytes(7)), {"embedded_pe_after_offset_zero"}),
    "two-pes.bin": (minimal_pe() + minimal_pe(), {"embedded_pe_after_offset_zero"}),
    "upx.exe": (minimal_pe((b"UPX0", b"UPX1")), {"upx_packed_pe"}),
    "base64.txt": (f'payload = "{_B64_PE_HEAD}"\n'.encode("ascii"), {"base64_encoded_pe_header"}),
    "base64-utf16.bin": (f'payload = "{_B64_PE_HEAD}"\n'.encode("utf-16-le"), {"base64_encoded_pe_header"}),
    "powershell.txt": (_COMMAND_LINE.encode("ascii"), {"powershell_encoded_command"}),
    "powershell-utf16.bin": (_COMMAND_LINE.encode("utf-16-le"), {"powershell_encoded_command"}),
    # What must not match: an ordinary PE that starts at the first byte, and text that only holds pieces of the patterns.
    "plain.exe": (minimal_pe((b".text", b".data")), set()),
    "pieces.txt": (b"powershell -Command Get-Date; This program cannot be run in DOS mode.\n", set()),
}


def _pinned_yr() -> Path | None:
    """The ``yr`` of the lock's version, from ``tools.yaml`` or ``tools/yara_x/``; ``None`` where there is none (or another version)."""
    candidates: list[Path] = []
    with contextlib.suppress(OSError, ValueError, TypeError):
        candidates.append(load_tool_path(DEFAULT_TOOLS_CONFIG_PATH, "yara_x", missing_error="E_CONFIG_TOOL_YARA_X_REQUIRED"))
    candidates += sorted((REPO_ROOT / "tools" / "yara_x").glob("*/yr*"))
    lock = load_setup_lock(LOCK)
    assert lock is not None
    pinned = {artifact.version for artifact in lock.tools["yara_x"].values()}
    for candidate in candidates:
        if not candidate.is_file():
            continue
        shown = subprocess.run([str(candidate), "--version"], capture_output=True, text=True, check=False).stdout.split()  # noqa: S603
        if shown and shown[-1] in pinned:
            return candidate
    return None


@pytest.fixture(scope="module")
def yr() -> Path:
    found = _pinned_yr()
    if found is None:
        pytest.skip("the pinned yr is not installed here")
    return found


# --- the default configuration ---------------------------------------------------------------------------------------------


def _default_context(tmp_path: Path) -> McpContext:
    return make_context(tmp_path / "cases")


def test_the_default_configuration_names_the_sample_beside_config(tmp_path: Path) -> None:
    """YRS-018: ``config/mcp.yaml`` sets ``sample`` to ``yara-rules/sample.yar``, read from ``config/``, and the file is there."""
    context = _default_context(tmp_path)

    assert context.mcp_config.mcp.adhoc.yara.rule_sets == {"sample": str(SAMPLE)}
    assert SAMPLE.is_file()
    assert yara_rule_sets.rule_files(SAMPLE) == [SAMPLE]
    assert "sample" in available_rule_sets(context)


def test_list_adhoc_tools_shows_the_sample_as_an_operators_rule_set(tmp_path: Path) -> None:
    """YRS-018: ``rule_sets[]`` of ``yara_x.scan`` has ``sample`` with ``source: operator``, no version, its file present, and no path."""
    result = LIST_ADHOC_TOOLS_TOOL.handler(_default_context(tmp_path), {}).model_dump()

    scan = next(item for item in result["items"] if item["tool"] == "yara_x.scan")
    assert {"name": "sample", "source": "operator", "version": None, "available": True} in scan["rule_sets"]
    assert str(SAMPLE) not in str(result)


# --- the rules ---------------------------------------------------------------------------------------------------------------


def test_the_sample_compiles_without_a_warning(yr: Path, tmp_path: Path) -> None:
    """YRS-018: the pinned ``yr`` compiles the sample and says nothing on its standard error (a warning would be printed there)."""
    command = [str(yr), "compile", "--output", str(tmp_path / "sample.yarc"), str(SAMPLE)]
    compiled = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603

    assert (compiled.returncode, compiled.stderr) == (0, "")


def _matched(yr: Path, rules: Path, file: Path) -> set[str]:
    import json  # noqa: PLC0415 -- only here

    scanned = subprocess.run([str(yr), "scan", "--output-format", "ndjson", str(rules), str(file)], capture_output=True, text=True, check=True)  # noqa: S603
    return {rule["identifier"] for line in scanned.stdout.splitlines() if line.strip() for rule in json.loads(line)["rules"]}


#: The options of ``powershell`` that stand before a long Base64 argument, and whether each is a form of -EncodedCommand (the rule matches a prefix of the name, after ``-`` or ``/``).
_OPTIONS = {
    "-e": True,
    "-ec": True,
    "-en": True,
    "-enc": True,
    "-EncodedCommand": True,
    "-ENCODEDCOMMAND": True,
    "/enc": True,
    "-encodedcom": True,
    "-ep": False,  # ExecutionPolicy, not EncodedCommand
    "-ex": False,
    "-example": False,
    "-executionpolicy": False,
    "-enable": False,
    "-encodedarguments": False,  # pwsh 7's own parameter, which shares the first letters
    "-e2": False,
}


@pytest.mark.parametrize(("option", "is_encoded_command"), list(_OPTIONS.items()))
def test_only_the_forms_of_encodedcommand_match_the_powershell_rule(yr: Path, tmp_path: Path, option: str, is_encoded_command: bool) -> None:
    """YRS-018: ``-e``, ``-ec`` and the prefixes of ``-EncodedCommand`` (also after ``/``) match; ``-ep``, ``-example``, ``-enable`` and the like do not."""
    file = tmp_path / "command.txt"
    file.write_text(f"powershell.exe -NoProfile {option} {_ENCODED}\n", encoding="ascii")

    assert _matched(yr, SAMPLE, file) == ({"powershell_encoded_command"} if is_encoded_command else set())


@pytest.mark.parametrize("name", list(CASES))
def test_each_rule_matches_the_files_it_is_for_and_no_other(yr: Path, tmp_path: Path, name: str) -> None:
    """YRS-018: a PE that starts after the first byte (or twice), UPX section names, a Base64 PE header (ASCII and UTF-16LE) and an encoded PowerShell command (ASCII and UTF-16LE); an ordinary PE and text with only pieces match nothing."""
    content, expected = CASES[name]
    file = tmp_path / name
    file.write_bytes(content)

    assert _matched(yr, SAMPLE, file) == expected


# --- what git tracks ----------------------------------------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None or not (REPO_ROOT / ".git").exists(), reason="not a git work tree")
def test_git_tracks_the_sample_and_ignores_the_rest_of_the_directory() -> None:
    """YRS-018: ``git check-ignore`` ignores another file and a nested one in ``config/yara-rules/`` but not ``sample.yar``."""

    def ignored(path: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=REPO_ROOT, check=False).returncode == 0  # noqa: S603, S607

    assert not ignored("config/yara-rules/sample.yar")
    assert ignored("config/yara-rules/organization.yar")
    assert ignored("config/yara-rules/team/rules.yara")
