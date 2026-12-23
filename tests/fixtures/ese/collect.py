# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001, T201 -- a development script that writes the fixtures, not a module of a package
"""Write tests/fixtures/ese/<scenario>/ from the databases ``generate.py`` made and ``esentutl /r`` recovered.

    PYTHONPATH=. python tests/fixtures/ese/collect.py <root> [<scenario> ...]

``<root>`` holds ``dirty/<scenario>/`` (a copy of what ``generate.py`` wrote, taken before recovery) and ``out/<scenario>/``
(the same directory after ``esentutl /r Ese`` was run in it, which recovers the databases in place). For each scenario this
writes the dirty databases and the transaction logs compressed with xz, and ``expected.json``: what recovery made of each
database, as its rows and as a digest of every line of every tree.
"""

import json
import lzma
import sys
from pathlib import Path

from tests.ese_oracle import digest, rows

FIXTURES = Path(__file__).parent
DATABASES = ("Db.edb", "Db2.edb", "Current.mdb")


def collect(root: Path, scenario: str) -> None:
    dirty, recovered = root / "dirty" / scenario, root / "out" / scenario
    target = FIXTURES / scenario
    target.mkdir(exist_ok=True)
    for old in target.iterdir():
        old.unlink()
    for path in sorted(dirty.iterdir()):
        if (path.suffix == ".log" and not path.name.lower().endswith("tmp.log")) or path.name in DATABASES:
            (target / (path.name + ".xz")).write_bytes(lzma.compress(path.read_bytes(), preset=9 | lzma.PRESET_EXTREME))
    expected = {name: {"rows": rows(recovered / name), "nodes": digest(recovered / name)} for name in DATABASES if (recovered / name).exists()}
    (target / "expected.json").write_text(json.dumps(expected, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(scenario, {name: sum(len(v) for v in item["rows"].values()) for name, item in expected.items()})


def main() -> None:
    root = Path(sys.argv[1]).resolve()
    for scenario in sys.argv[2:] or sorted(path.name for path in (root / "dirty").iterdir()):
        collect(root, scenario)


if __name__ == "__main__":
    main()
