# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""PEH-008 to PEH-009b: writing one memory region with ``windows.vadinfo.VadInfo`` (docs/design/14-quality-and-ops.md 14.52)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from atoami.runners.memory.adhoc_worker import AdhocJobEnd
from tests.test_adhoc_worker import _run
from tests.test_dump_worker import _accept, _case, _dumps, _fake_dump_vol, _finish, _manifest

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

VADINFO = "windows.vadinfo.VadInfo"
STR = "builtins.str"
INT = "builtins.int"
HEX = "volatility3.framework.renderers.format_hints.Hex"

VADINFO_HEADER = {
    "columns": [
        {"name": "PID", "type": INT},
        {"name": "Process", "type": STR},
        {"name": "Offset", "type": HEX},
        {"name": "Start VPN", "type": HEX},
        {"name": "End VPN", "type": HEX},
        {"name": "Tag", "type": STR},
        {"name": "Protection", "type": STR},
        {"name": "CommitCharge", "type": INT},
        {"name": "PrivateMemory", "type": INT},
        {"name": "Parent", "type": HEX},
        {"name": "File", "type": STR},
        {"name": "File output", "type": STR},
    ]
}

START = 0x7FF600000000
END = START + 0x3FFF
NAME = f"pid.7.vad.{START:#x}-{END:#x}.dmp"
ADDRESS = START + 0x1234
ARGS = {"pid": 7, "address": ADDRESS}
#: The bytes of the region ``NAME`` names (inclusive bounds): what the real plugin writes, and what the absent-page check holds the file to.
REGION_BYTES = END - START + 1
NO_FILE = {"absent": "NotApplicableValue"}


def _row(name: str, *, file: object = NO_FILE) -> list[Any]:
    return [7, "evil.exe", 0xFFFFA000000, START, END, "VadS", "PAGE_READWRITE", 4, 1, 0, file, name]


def _plan(**plan: Any) -> dict[str, Any]:  # noqa: ANN401 -- the stub's plan
    return {"header": VADINFO_HEADER, **plan}


def test_one_region_is_written_and_registered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-009: a region holding the address gives one derived_files with one file and one manifest row."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME]))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)

    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    assert _dumps(case_dir) == ["derived_files-001"]
    dumped = case_dir / "host-1" / "dumped" / "memory_dir-001"
    assert [path.name for path in (dumped / "derived_files-001").iterdir()] == [NAME]
    manifest = json.loads((dumped / "derived_files-001.json").read_text(encoding="utf-8"))
    assert manifest["tool"] == VADINFO
    assert len(manifest["rows"]) == 1
    assert manifest["rows"][0]["file_output"] == NAME
    assert _finish(case_dir, "op-1")[0] == "success"


def test_an_address_that_no_region_holds_writes_nothing_and_names_the_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-009: no row and no file; the job fails and the address is the target that could not be written."""
    case_dir, _ = _case(tmp_path)
    log = "volatility3.plugins.windows.vadinfo: nothing"
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[], files={}, named=[], stderr_lines=[log]))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)

    result = _run(case_dir, "op-1", tmp_path, vol)

    assert result.error_code == "E_ADHOC_DUMP_NOTHING_WRITTEN"
    assert _dumps(case_dir) == []
    failures = _finish(case_dir, "op-1")[2]["dump_failures"]
    assert failures["targets"] == [{"requested": {"address": ADDRESS}}]


def test_a_region_larger_than_volatilitys_own_limit_is_written_when_max_bytes_allows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-009b: the worker passes --dump and --maxsize=0, so a region reported as 2 GiB is not skipped by Volatility's 1 GiB default."""
    case_dir, _ = _case(tmp_path)
    argv_file = tmp_path / "argv.jsonl"
    plan = _plan(rows=[_row(NAME)], files={NAME: REGION_BYTES}, named=[NAME], region_size=2 << 30, argvfile=str(argv_file))
    vol = _fake_dump_vol(tmp_path, monkeypatch, plan)
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=1 << 20)

    assert _run(case_dir, "op-1", tmp_path, vol).end is AdhocJobEnd.COMPLETED

    argv = json.loads(argv_file.read_text(encoding="utf-8").splitlines()[-1])
    assert "--dump" in argv
    assert "--maxsize=0" in argv
    assert _dumps(case_dir) == ["derived_files-001"]
    assert [row["file_output"] for row in _manifest_rows(case_dir)] == [NAME]


def test_a_region_over_max_bytes_fails_as_too_large_and_registers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PEH-009b: max_bytes is the only bound, so a region bigger than it ends as E_ADHOC_DUMP_TOO_LARGE."""
    case_dir, _ = _case(tmp_path)
    vol = _fake_dump_vol(tmp_path, monkeypatch, _plan(rows=[_row(NAME)], files={NAME: 500}, named=[NAME]))
    _accept(case_dir, "op-1", tool=VADINFO, args=ARGS, max_bytes=100)

    assert _run(case_dir, "op-1", tmp_path, vol).error_code == "E_ADHOC_DUMP_TOO_LARGE"
    assert _dumps(case_dir) == []


def _manifest_rows(case_dir: Path) -> list[dict[str, Any]]:
    manifest = json.loads((case_dir / "host-1" / "dumped" / "memory_dir-001" / "derived_files-001.json").read_text(encoding="utf-8"))
    assert _manifest(case_dir) is not None
    return manifest["rows"]
