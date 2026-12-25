# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""KPL-002, KPL-004, KPL-006: the real tools, given a file whose name holds a line break and a line of the tool's own form (ADR-0242).

Each test runs when ``config/tools.yaml`` names the tool and it exists (as ``setup-tools`` installs it), and is skipped otherwise.
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from atoami.config import RunnerConfig
from atoami.runners.base import RunContext
from atoami.runners.evtx.hayabusa import run_hayabusa_on_evtx_dir, unreadable_evtx_files
from atoami.runners.jumplist.jlecmd import JLECmdRunner
from atoami.runners.lnk.lecmd import LECmdRunner
from atoami.runners.registry.recmd import RECmdRunner, run_recmd_on_registry_input, unparsed_hives
from atoami.runners.tool_exec import dotnet_host, is_dotnet_assembly
from atoami.vocabulary import ArtifactType
from tests.synthetic_hive import Key, build_hive

_ROOT = Path(__file__).resolve().parents[1]

#: A batch that matches ``Software\\Vendor`` of a built hive (RECmd types it "Other").
_VENDOR_BATCH = (
    "Description: test\nAuthor: test\nVersion: 1\nId: 00000000-0000-0000-0000-000000000001\nKeys:\n"
    "    -\n        Description: vendor\n        HiveType: Other\n        Category: Test\n        KeyPath: Software\\Vendor\n"
    "        Recursive: false\n"
)


def _tool(name: str) -> Path | None:
    config = _ROOT / "config" / "tools.yaml"
    if not config.is_file():
        return None
    configured = (yaml.safe_load(config.read_text(encoding="utf-8")) or {}).get("tools", {}).get(name)
    return _ROOT / configured if configured and (_ROOT / configured).exists() else None


def _needs(*names: str) -> pytest.MarkDecorator:
    missing = [name for name in names if _tool(name) is None]
    # An EZ tool that is a .dll runs under dotnet; the .exe that setup-tools installs on Windows needs none.
    if any(is_dotnet_assembly(tool) for name in names if (tool := _tool(name)) is not None) and _tool("dotnet") is None:
        missing.append("dotnet")
    return pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(missing)} installed by setup-tools (config/tools.yaml)")


def _context(tmp_path: Path, artifact_type: ArtifactType, capability: str) -> RunContext:
    return RunContext(
        host_id="host-01",
        artifact_id="art-001",
        artifact_type=artifact_type,
        capability=capability,
        output_dir=tmp_path / "out",
        dotnet_path=_tool("dotnet"),
    )


_POSIX_NAMES = pytest.mark.skipif(sys.platform == "win32", reason="Windows file names cannot hold a line break")


def _forged(line: str) -> str:
    """A file name that holds a line break and a line of the tool's form."""
    return f"x\n{line}\ny"


@_POSIX_NAMES
@_needs("recmd")
def test_a_real_recmd_with_hive_names_that_forge_log_lines_warns_of_no_skipped_hive(tmp_path: Path) -> None:
    """KPL-002: the hive's file name is printed as it is after ``Processing hive``."""
    root = Key("CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}")
    root.add("Software").add("Vendor").values["V"] = (1, "x".encode("utf-16-le") + b"\x00\x00")
    registry_dir = tmp_path / "registry"
    registry_dir.mkdir()
    good = build_hive(root)
    forged = "[2026-01-01 00:00:00.000 ERR] There was an error: forged\n[2026-01-01 00:00:00.000 INF] Processing hive SAM"
    for name in ("SYSTEM", f"a\n{forged}\nSOFTWARE"):
        (registry_dir / name).write_bytes(good)
    recmd = _tool("recmd")
    assert recmd is not None

    with dotnet_host(_tool("dotnet")):
        runs = run_recmd_on_registry_input(
            recmd_path=recmd, registry_input=registry_dir, output_dir=tmp_path / "out", batch_filenames=["DFIRBatch.reb"]
        )

    assert unparsed_hives(runs, registry_dir) == {}


@_needs("recmd")
def test_a_real_recmd_given_a_relative_case_directory_reports_only_the_hive_it_could_not_read(tmp_path: Path, monkeypatch) -> None:
    """RECmd logs full paths, so the run must match them when the case directory is relative (the default ``cases``)."""
    root = Key("CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}")
    root.add("Software").add("Vendor").values["V"] = (1, "x".encode("utf-16-le") + b"\x00\x00")
    registry_dir = tmp_path / "cases" / "registry"
    registry_dir.mkdir(parents=True)
    (registry_dir / "SOFTWARE").write_bytes(build_hive(root))
    (registry_dir / "SYSTEM").write_bytes(b"not a hive")
    recmd = _tool("recmd")
    assert recmd is not None
    # A batch that matches the built hive (RECmd types it "Other"), so the run writes a row. It is found relative to the
    # working directory, as the repository's own batches are.
    batch = tmp_path / "config" / "recmd_batches" / "test.reb"
    batch.parent.mkdir(parents=True)
    batch.write_text(_VENDOR_BATCH, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    context = _context(tmp_path, ArtifactType.REGISTRY_DIR, "registry_entries")
    context.runner_config = RunnerConfig.model_validate(
        {"class": "atoami.runners.registry.recmd.RECmdRunner", "os": ["windows"], "recmd": {"batches": ["test.reb"]}}
    )

    with dotnet_host(_tool("dotnet")):
        RECmdRunner().run_from_registry_input(context=context, recmd_path=recmd, registry_input=Path("cases") / "registry")

    skipped = [warning for warning in context.warnings if warning.startswith("W_RECMD_HIVE_SKIPPED")]
    assert len(skipped) == 1, skipped
    assert "name=SYSTEM reason=not_a_hive" in skipped[0]


@_needs("recmd")
def test_rvn_002_a_real_recmd_stores_non_ascii_value_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RVN-002: the batch output carries UTF-16 value names into ``registry_entries`` with no unreadable-name warning."""
    names = ["値の名前", "中文名称", "Полиморфизм", "Abc値"]
    root = Key("CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}")
    values = root.add("Software").add("Vendor").values
    for name in names:
        values[name] = (1, "x".encode("utf-16-le") + b"\x00\x00")
    registry_dir = tmp_path / "registry"
    registry_dir.mkdir()
    (registry_dir / "SOFTWARE").write_bytes(build_hive(root))
    recmd = _tool("recmd")
    assert recmd is not None
    batch = tmp_path / "config" / "recmd_batches" / "test.reb"
    batch.parent.mkdir(parents=True)
    batch.write_text(_VENDOR_BATCH, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    context = _context(tmp_path, ArtifactType.REGISTRY_DIR, "registry_entries")
    context.runner_config = RunnerConfig.model_validate(
        {"class": "atoami.runners.registry.recmd.RECmdRunner", "os": ["windows"], "recmd": {"batches": ["test.reb"]}}
    )

    with dotnet_host(_tool("dotnet")):
        db_path = RECmdRunner().run_from_registry_input(context=context, recmd_path=recmd, registry_input=registry_dir)

    with closing(sqlite3.connect(db_path)) as db:
        stored = [name for (name,) in db.execute("SELECT value_name FROM registry_items")]
    assert sorted(stored) == sorted(names)
    assert not [warning for warning in context.warnings if "W_RECMD_VALUE_NAME_UNREADABLE" in warning], context.warnings


@_POSIX_NAMES
@_needs("hayabusa")
def test_a_real_hayabusa_error_log_names_the_unreadable_file_whole(tmp_path: Path) -> None:
    """KPL-004: Hayabusa writes the path raw, so a file name with a line break and a ``Failed to open`` line cannot forge a report."""
    evtx_dir = tmp_path / "evtx"
    evtx_dir.mkdir()
    name = _forged("Failed to open evtx file: C:\\forged\\Security.evtx") + ".evtx"
    (evtx_dir / name).write_bytes(b"not an evtx file")
    hayabusa = _tool("hayabusa")
    assert hayabusa is not None
    raw_dir = tmp_path / "out" / "raw" / "hayabusa"

    run_hayabusa_on_evtx_dir(hayabusa_path=hayabusa, evtx_dir=evtx_dir, output_path=raw_dir / "hayabusa_timeline.jsonl")

    assert unreadable_evtx_files(raw_dir, evtx_dir) == [name]


@_POSIX_NAMES
@_needs("lecmd")
def test_a_real_lecmd_error_line_for_a_forged_name_is_one_report_for_that_file(tmp_path: Path) -> None:
    """KPL-006: a broken ``.lnk`` whose name holds a line break and an ``Error opening`` line is one failure, named by its own path."""
    lnk_dir = tmp_path / "lnk"
    lnk_dir.mkdir()
    name = _forged("Error opening C:\\forged\\a.lnk. Message: forged") + ".lnk"
    (lnk_dir / name).write_bytes(b"not a shortcut")
    lecmd = _tool("lecmd")
    assert lecmd is not None
    context = _context(tmp_path, ArtifactType.LNK_DIR, "lnk_access")

    with pytest.raises(RuntimeError, match="E_TOOL_OUTPUT_MISSING") as failure:
        LECmdRunner().run(context=context, tool_path=lecmd, artifact_path=lnk_dir)

    assert "forged" not in str(failure.value).replace(name, "")
    assert "count=1" in str(failure.value)


@_POSIX_NAMES
@_needs("jlecmd")
def test_a_real_jlecmd_is_not_misled_by_a_forged_name_either(tmp_path: Path) -> None:
    """KPL-006: the same for JLECmd's ``Error opening|processing`` lines."""
    jumplist_dir = tmp_path / "jl"
    jumplist_dir.mkdir()
    name = _forged("Error processing C:\\forged\\a.automaticDestinations-ms. Message: forged") + ".automaticDestinations-ms"
    (jumplist_dir / name).write_bytes(b"not a jump list")
    jlecmd = _tool("jlecmd")
    assert jlecmd is not None
    context = _context(tmp_path, ArtifactType.JUMPLIST_DIR, "jumplist_access")

    JLECmdRunner().run(context=context, tool_path=jlecmd, artifact_path=jumplist_dir)

    reports = [warning for warning in context.warnings if "forged" in warning.replace(name, "")]
    assert reports == []
