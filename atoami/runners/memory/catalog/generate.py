# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Maintainer script that writes ``columns.json`` (docs/design/10-normalized-schema.md 10.1).

It runs every plugin ``capabilities.yaml`` lists on a reference memory image with the project's renderer and
copies the column declaration each plugin prints on its first line. Volatility builds some plugins' columns at
run time, so they cannot be read from its source. Run it again whenever the pinned Volatility changes::

    python -m atoami.runners.memory.catalog.generate --vol <path to vol> --memory-dir <memory_dir>

``columns.json`` records what was observed and is never edited by hand.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from atoami.runners.memory.catalog.model import CAPABILITIES_PATH, COLUMNS_PATH
from atoami.runners.memory.inputs import resolve_memory_inputs
from atoami.runners.memory.volatility import build_volatility_command
from atoami.vocabulary import load_yaml

_VERSION = re.compile(r"Volatility 3 Framework (\S+)")


def volatility_version(vol_path: Path) -> str:
    """The Framework version ``vol -h`` reports."""
    completed = subprocess.run([str(vol_path), "-h"], capture_output=True, text=True, check=False)  # noqa: S603
    found = _VERSION.search(completed.stdout + completed.stderr)
    if found is None:
        msg = f"could not read the Volatility version from `{vol_path} -h`"
        raise SystemExit(msg)
    return found.group(1)


def declared_columns(command: list[str], work_dir: Path, plugin: str) -> list[dict[str, str]]:
    """Run one plugin to completion and return the columns of its first output line."""
    output = work_dir / f"{plugin}.jsonl"
    with output.open("wb") as handle:
        completed = subprocess.run(command, stdout=handle, stderr=subprocess.PIPE, check=False)  # noqa: S603
    if completed.returncode != 0:
        tail = completed.stderr.decode("utf-8", errors="replace").strip().splitlines()[-3:]
        msg = f"{plugin} failed (exit {completed.returncode}): {' | '.join(tail)}"
        raise SystemExit(msg)
    with output.open(encoding="utf-8") as stream:
        header = json.loads(stream.readline())
    return header["columns"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--vol", type=Path, required=True, help="the vol executable of the pinned Volatility environment")
    parser.add_argument("--memory-dir", type=Path, required=True, help="a Windows memory_dir (image, pagefile.sys, swapfile.sys)")
    parser.add_argument("--workers", type=int, default=2, help="plugins run at once")
    args = parser.parse_args(argv)

    with CAPABILITIES_PATH.open(encoding="utf-8") as stream:
        entries = load_yaml(stream)["capabilities"]
    plugins = [plugin for entry in entries if entry["os"] == "windows" for plugin in entry["plugins"]]
    if any(entry["os"] != "windows" for entry in entries):
        msg = "only Windows plugins can be generated until a Linux reference image is available"
        raise SystemExit(msg)

    inputs = resolve_memory_inputs(args.memory_dir, warnings=[])
    version = volatility_version(args.vol)
    with tempfile.TemporaryDirectory() as work, ThreadPoolExecutor(max_workers=args.workers) as pool:
        work_dir = Path(work)
        futures = {
            plugin: pool.submit(declared_columns, build_volatility_command(vol_path=args.vol, inputs=inputs, plugin=plugin), work_dir, plugin)
            for plugin in plugins
        }
        columns = {plugin: future.result() for plugin, future in futures.items()}

    document = {"volatility_version": version, "plugins": columns}
    COLUMNS_PATH.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(f"wrote {COLUMNS_PATH} for {len(columns)} plugins (Volatility {version})\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
