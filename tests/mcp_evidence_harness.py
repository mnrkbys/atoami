# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Fixtures for the evidence tools: a case whose artifacts hold real files, and a reader for the access log."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest

from atoami.cli import main
from atoami.core.case import _sha256_for_path
from atoami.core.integrity import record_integrity_table, scan_tree, tree_sha256
from atoami.mcp.access_log import access_log_path
from tests.fake_tool import python_script_launcher
from tests.installed_tools import configured_tool
from tests.mcp_harness import make_context, write_case

if TYPE_CHECKING:
    from pathlib import Path

CASE_ID = "IR-EV"
HOST_ID = "DC01"


def write_files(root: Path, files: dict[str, bytes | str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return root


def artifact_entry(artifact_id: str, artifact_type: str, path: Path, **extra: Any) -> dict[str, Any]:  # noqa: ANN401 -- manifest fields are YAML values
    return {
        "artifact_id": artifact_id,
        "type": artifact_type,
        "path": str(path),
        "sha256": _sha256_for_path(path),
        "registered_at": "2026-01-01T00:00:00Z",
        **extra,
    }


def evidence_case(
    tmp_path: Path, files: dict[str, bytes | str], *, artifact_type: str = "file_collection", artifact_id: str = "file_collection-001"
) -> tuple[Any, Path, Path]:
    """A case with one host and one artifact registered by absolute path over ``files``; returns ``(context, case_dir, root)``."""
    root = write_files(tmp_path / "evidence" / artifact_id, files)
    cases = tmp_path / "cases"
    case_dir = write_case(
        cases,
        CASE_ID,
        hosts=[{"host_id": HOST_ID, "hostname": None, "os": "windows", "artifacts": [artifact_entry(artifact_id, artifact_type, root)]}],
    )
    return make_context(cases), case_dir, root


def give_table(case_dir: Path, root: Path, artifact_id: str = "file_collection-001") -> None:
    """Write the integrity table the pipeline would have written for the artifact as it is now."""
    entries = scan_tree(root)
    assert record_integrity_table(case_dir, HOST_ID, artifact_id, tree_sha256(entries), entries)


def extracted_case(tmp_path: Path, *extract_args: str) -> tuple[Any, Path]:
    """A case made by the CLI from a synthetic disk image and extracted into derived artifacts; returns ``(context, case_dir)``."""
    from tests.synthetic_image import build_disk_image  # noqa: PLC0415

    cases = tmp_path / "cases"
    image = tmp_path / "evidence" / "disk.raw"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(build_disk_image())
    assert main(["create-case", "--case-id", CASE_ID, "--cases-dir", str(cases)]) == 0
    assert main(["add-host", "--case-id", CASE_ID, "--cases-dir", str(cases), "--host-id", HOST_ID, "--os", "windows"]) == 0
    assert (
        main(["add-artifact", "--case-id", CASE_ID, "--cases-dir", str(cases), "--host-id", HOST_ID, "--type", "disk_image", "--path", str(image)])
        == 0
    )
    argv = [
        "extract",
        "--case-id",
        CASE_ID,
        "--cases-dir",
        str(cases),
        "--host-id",
        HOST_ID,
        "--artifact-id",
        "disk_image-001",
        "--profiles-dir",
        "config/extract_profiles",
        *extract_args,
    ]
    assert main(argv) == 0
    return make_context(cases), cases / CASE_ID


def access_entries(case_dir: Path) -> list[dict[str, Any]]:
    path = access_log_path(case_dir)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM access_entries ORDER BY id")]


# --- a stand-in for RECmd ---------------------------------------------------------------------------------------------

#: A registry hive header: ``regf`` and equal sequence numbers (clean). Enough for the tools to treat the file as a hive.
HIVE_BYTES = b"regf" + b"\x00" * 4092


def _fake_recmd_source() -> str:
    return """import json, os, sys, time
args = sys.argv[1:]
cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_recmd.json")))
with open(cfg["log"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args == ["--version"]:
    if cfg.get("version_sleep"):
        time.sleep(cfg["version_sleep"])
    print(cfg.get("version_text", "RECmd version 2.0.0.0"))
    sys.exit(0)
if cfg.get("sleep"):
    time.sleep(cfg["sleep"])
hive = args[args.index("-f") + 1]
# The server hands RECmd a link with a name it chose (ADR-0237); the scenario is the original hive's.
name = os.path.basename(os.path.realpath(hive))
scenario = cfg["hives"].get(name, {})
if "--recover" in args and args[args.index("--recover") + 1] == "false":
    # What RECmd leaves out without the recovery: a scenario's "norecover" entries replace the ones above.
    scenario = {**scenario, **scenario.get("norecover", {})}
# RECmd's first line: its arguments joined with spaces, the query among them as given.
print("Command line: " + " ".join(args))
print("Processing hive", hive)
# What the hive's parse warnings print before anything else (they may hold its key names, ADR-0240).
for line in scenario.get("before", []):
    print(line)
if scenario.get("unreadable"):
    # What RECmd 2026.11.0 prints for a hive whose contents it cannot read: nothing written, exit code 0.
    print("Root nk record not found")
    print("1 hive(s) could not be processed")
    sys.exit(0)
if "--kn" in args:
    query = args[args.index("--kn") + 1]
    node = scenario.get("kn", {}).get(query)
    if node is None:
        if not scenario.get("silent"):
            # RECmd 2026.11.0's own line for a hive it read without the key.
            print("Key " + query + " not found")
        sys.exit(0)
    out = args[args.index("--json") + 1]
    with open(os.path.join(out, node["KeyName"] + ".json"), "w", encoding="utf-8") as handle:
        handle.write(node["raw"] if "raw" in node else json.dumps(node))
    for line in scenario.get("after", []):
        print(line)
    sys.exit(0)
for flag in ("--sk", "--sv", "--sd"):
    if flag in args:
        lines = scenario.get(flag, [])
        count = scenario.get("found_count", sum(line.lstrip("\t ").startswith("Key: ") for line in lines))
        # RECmd 2026.11.0's own lines: the count of hits and the hive's path as given, then the hits indented; or none.
        if scenario.get("no_count"):
            pass
        elif count:
            print("\tFound {:,} search {} in {}".format(count, "hit" if count == 1 else "hits", scenario.get("found_path", hive)))
        else:
            print("\tNothing found")
        for line in lines:
            print(line if line.startswith(("\t", " ")) or not line.startswith("Key: ") else "\t" + line)
        for line in scenario.get("after", []):
            print(line)
        print()
"""


@dataclass(frozen=True, slots=True)
class FakeRecmd:
    """A RECmd stand-in that prints what a real one printed for the same questions, and records how it was called."""

    tools_config: Path
    log: Path
    script: Path

    def calls(self) -> list[list[str]]:
        import json  # noqa: PLC0415

        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def asked(self) -> list[list[str]]:
        """The calls that were questions, not ``--version``."""
        return [call for call in self.calls() if call != ["--version"]]


def install_fake_recmd(  # noqa: PLR0913 -- what the stand-in prints, how slow it is, and how it is launched
    tmp_path: Path,
    hives: dict[str, dict[str, Any]],
    *,
    as_dll: bool = False,
    sleep: float = 0,
    version_sleep: float = 0,
    version_text: str | None = None,
) -> FakeRecmd:
    """Put the stand-in and a ``tools.yaml`` for it under ``tmp_path``; ``as_dll`` runs it through a stand-in ``dotnet``."""
    import json  # noqa: PLC0415
    import stat  # noqa: PLC0415
    import sys  # noqa: PLC0415

    tools = tmp_path / "fake-tools"
    tools.mkdir(parents=True, exist_ok=True)
    log = tools / "calls.jsonl"
    log.unlink(missing_ok=True)
    config: dict[str, Any] = {"log": str(log), "hives": hives, "sleep": sleep, "version_sleep": version_sleep}
    if version_text is not None:
        config["version_text"] = version_text
    (tools / "fake_recmd.json").write_text(json.dumps(config), encoding="utf-8")
    windows = os.name == "nt"  # no shebang there: the interpreter is named by a batch file
    script = tools / ("RECmd.dll" if as_dll else "RECmd.py" if windows else "RECmd")
    body = _fake_recmd_source()
    script.write_text(body if as_dll else f"#!{sys.executable}\n{body}", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    if windows and not as_dll:
        script = python_script_launcher(script)
    lines = [f"tools:\n  recmd: {script}\n"]
    if as_dll:
        dotnet = tools / ("dotnet.bat" if windows else "dotnet")
        dotnet.write_text(f'@echo off\r\n"{sys.executable}" %*\r\n' if windows else f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
        dotnet.chmod(dotnet.stat().st_mode | stat.S_IEXEC)
        lines.append(f"  dotnet: {dotnet}\n")
    tools_config = tools / "tools.yaml"
    tools_config.write_text("".join(lines), encoding="utf-8")
    return FakeRecmd(tools_config=tools_config, log=log, script=script)


def with_tools(context: Any, fake: FakeRecmd) -> Any:  # noqa: ANN401 -- an McpContext
    """The context pointed at the stand-in's ``tools.yaml``."""
    from dataclasses import replace  # noqa: PLC0415

    return replace(context, tools_config_path=fake.tools_config)


def installed_rg() -> Path | None:
    """The ripgrep ``config/tools.yaml`` points at (or the one ``ATOAMI_RG`` names), if any."""
    import os  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    if named := os.environ.get("ATOAMI_RG"):
        override = Path(named)
        return override if override.is_file() and override.name in {"rg", "rg.exe"} else None
    path = configured_tool("rg")
    return path if path is not None and path.is_file() else None


requires_rg = pytest.mark.skipif(installed_rg() is None, reason="ripgrep is not installed (setup-tools install --tool rg, or set ATOAMI_RG)")


def with_rg(context: Any, tmp_path: Path, rg: Path | None = None) -> Any:  # noqa: ANN401 -- the server's context
    """``context`` with ``tools.rg`` set to ``rg`` (the installed one by default; a path that does not exist makes ripgrep unavailable)."""
    import json  # noqa: PLC0415
    from dataclasses import replace  # noqa: PLC0415

    path = rg or installed_rg()
    tools = tmp_path / "tools.yaml"
    tools.write_text(f"tools:\n  rg: {json.dumps(str(path))}\n" if path else "tools: {}\n", encoding="utf-8")
    return replace(context, tools_config_path=tools)
