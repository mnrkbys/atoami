# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001, T201 -- a development script that writes a fixture file, not a module of a package
"""Write tests/fixtures/ese/record_types.json: how replay treats each record type, and which fixtures hold it.

    python record_types.py

The classification (apply, skip, delimit, attach or unsupported) is the one ``records.CLASSES`` holds, checked against
``esentutl /r`` by the scenarios; ``scenarios`` lists the fixtures whose logs contain the type. ``tests/test_ese_replay.py``
reads this file back and requires it to match the implementation, so a type cannot be moved to another class, or an applied
type left without a fixture, unnoticed.
"""

import json
import lzma
import sys
from pathlib import Path

from atoami.runners.ese_replay import logfile, records

FIXTURES = Path(__file__).parent


def types_in(scenario: Path) -> set[int]:
    found: set[int] = set()
    for path in sorted(scenario.glob("*.log.xz")):
        data = lzma.decompress(path.read_bytes())
        header = logfile.read_header(data)
        if header is not None:
            found.update(record.record_type for record in logfile.read_records(data, header))
    return found


def build() -> dict[str, dict[str, object]]:
    scenarios = {path.name: types_in(path) for path in sorted(FIXTURES.iterdir()) if path.is_dir()}
    return {
        str(number): {
            "name": records.NAMES[number],
            "class": records.CLASSES[number].value,
            "scenarios": [name for name, present in scenarios.items() if number in present],
        }
        for number in sorted(records.CLASSES)
    }


def main() -> None:
    document = {"types": build()}
    (FIXTURES / "record_types.json").write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    print(f"{len(document['types'])} types", file=sys.stderr)


if __name__ == "__main__":
    main()
