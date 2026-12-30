# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The repository's ``persistence.reb`` and ``host-config.reb`` against a real RECmd and built hives (ADR-0293, ADR-0300).

A wrong key path or a misspelt hive type gives no error and no row, so every entry of the batch is run
against a hive that holds it. Skipped where setup-tools has not installed RECmd.
"""

from __future__ import annotations

import csv
import subprocess
from collections import Counter
from pathlib import Path

import pytest
import yaml

from tests.synthetic_hive import Key, build_hive

_ROOT = Path(__file__).resolve().parents[1]
_BATCHES = [_ROOT / "config" / "recmd_batches" / name for name in ("persistence.reb", "host-config.reb")]
_HIVE_FILES = {"SYSTEM": "SYSTEM", "SOFTWARE": "SOFTWARE", "SECURITY": "SECURITY", "NTUSER": "NTUSER.DAT", "USRCLASS": "UsrClass.dat"}
_REG_SZ = 1


def _entries(batch: Path) -> list[dict]:
    return yaml.safe_load(batch.read_text(encoding="utf-8"))["Keys"]


def _key_path(entry: dict) -> str:
    return entry["KeyPath"].replace("ControlSet00*", "ControlSet001").replace("*", "x")


def _tool(name: str) -> Path | None:
    config = _ROOT / "config" / "tools.yaml"
    if not config.is_file():
        return None
    configured = (yaml.safe_load(config.read_text(encoding="utf-8")) or {}).get("tools", {}).get(name)
    return _ROOT / configured if configured and (_ROOT / configured).exists() else None


@pytest.mark.skipif(_tool("recmd") is None or _tool("dotnet") is None, reason="needs recmd and dotnet installed by setup-tools")
@pytest.mark.parametrize("batch", _BATCHES, ids=[batch.stem for batch in _BATCHES])
def test_a_real_recmd_outputs_a_row_for_every_entry_of_the_batch(tmp_path: Path, batch: Path) -> None:
    roots = {hive_type: Key("ROOT") for hive_type in _HIVE_FILES}
    for entry in _entries(batch):
        key = roots[entry["HiveType"]]
        for part in _key_path(entry).split("\\"):
            key = key.add(part)
        name = entry.get("ValueName", "V")
        key.values["" if name == "(default)" else name] = (_REG_SZ, "planted".encode("utf-16-le") + b"\x00\x00")
    hives = tmp_path / "hives"
    hives.mkdir()
    for hive_type, root in roots.items():
        (hives / _HIVE_FILES[hive_type]).write_bytes(build_hive(root, file_name=_HIVE_FILES[hive_type]))

    command = [_tool("dotnet"), _tool("recmd"), "-d", hives, "--bn", batch, "--csv", tmp_path / "out", "--csvf", "r.csv", "--nl", "false"]
    subprocess.run([str(part) for part in command], check=True, capture_output=True)  # noqa: S603 -- the configured tools on built hives

    with (tmp_path / "out" / "r.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = [
            (row["Description"], Path(row["HivePath"]).name, row["KeyPath"].partition("\\")[2].casefold(), row["ValueName"])
            for row in csv.DictReader(handle)
        ]
    expected = [
        (entry["Description"], _HIVE_FILES[entry["HiveType"]], _key_path(entry).casefold(), entry.get("ValueName", "V")) for entry in _entries(batch)
    ]
    assert [item for item in expected if item not in rows] == []
    # One value in one row: a wildcard entry must not overlap an entry that names the key.
    assert [row for row, count in Counter(row[1:] for row in rows).items() if count > 1] == []
