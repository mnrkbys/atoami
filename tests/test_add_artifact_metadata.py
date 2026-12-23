# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``add-artifact --metadata`` stores the user-set keys and writes nothing for a rejected one (docs/design/14-quality-and-ops.md 14.20 PGF-007)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from atoami.cli import main

CASE_ID = "IR-2026-021"
HOST_ID = "windows-host-001"


def _case(tmp_path: Path) -> tuple[Path, Path]:
    cases_dir = tmp_path / "cases"
    memory_dir = tmp_path / "memory"
    memory_dir.mkdir()
    (memory_dir / "memory.raw").write_bytes(b"image")
    (memory_dir / "pagefile_d.bin").write_bytes(b"page-file-bytes")
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases_dir)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases_dir), "--host-id", HOST_ID, "--os", "windows"]) == 0
    return cases_dir, memory_dir


def _add(cases_dir: Path, memory_dir: Path, metadata: object) -> int:
    argv = [
        "add-artifact",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases_dir),
        "--host-id",
        HOST_ID,
        "--type",
        "memory_dir",
        "--path",
        str(memory_dir),
    ]
    return main([*argv, "--metadata", metadata if isinstance(metadata, str) else json.dumps(metadata)])


def _artifacts(cases_dir: Path) -> list[dict[str, object]]:
    manifest = yaml.safe_load((cases_dir / CASE_ID / "case.yaml").read_text(encoding="utf-8"))
    return manifest["hosts"][0]["artifacts"]


def test_the_swap_files_given_on_the_command_line_are_stored(tmp_path: Path) -> None:
    cases_dir, memory_dir = _case(tmp_path)
    mapping = {"D:\\pagefile.sys": "pagefile_d.bin"}

    assert _add(cases_dir, memory_dir, {"swap_files": mapping}) == 0

    [artifact] = _artifacts(cases_dir)
    assert artifact["metadata"]["swap_files"] == mapping  # type: ignore[index]


@pytest.mark.parametrize(
    "metadata",
    [
        {"swap_files": {"D:\\pagefile.sys": "not-there.bin"}},
        {"swap_files": ["pagefile_d.bin"]},
        {"path_base": "case_root"},
        "[1]",
        "{not json",
    ],
)
def test_a_rejected_metadata_registers_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str], metadata: object) -> None:
    cases_dir, memory_dir = _case(tmp_path)

    assert _add(cases_dir, memory_dir, metadata) != 0

    assert "E_" in capsys.readouterr().err
    assert _artifacts(cases_dir) == []
