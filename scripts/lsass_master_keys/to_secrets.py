# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Turn the JSON of ``lsass_master_keys.LsassMasterKeys`` into GUID-to-key pairs in the shape of ``dpapi_master_keys`` (ADR-0128, ADR-0129).

Standard library only. Reads the JSON that ``vol -r json`` prints (a list of row objects, rows possibly nested under
``__children``) from a file or standard input, keeps only the rows whose ``credtype`` is ``dpapi`` (a defensive second filter: any
other row is dropped), and prints one JSON object, GUID (lowercase, no braces) to key. The key is the 64-byte master key
(128 hexadecimal digits) or, when the row has no usable one, its SHA-1 (40 digits).

The output names no account. Place each pair by hand as README.md says. It holds secrets: it is printed to standard output
only, and no message of this script contains a key.

Exit status: 0 on success (including no dpapi rows), 1 on input that cannot be read as such rows.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

_GUID = re.compile(r"^\{?([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\}?$")
_KEY = re.compile(r"^[0-9a-fA-F]{128}$")
_SHA1 = re.compile(r"^[0-9a-fA-F]{40}$")


class InputError(ValueError):
    """The input is not the plugin's JSON, or a dpapi row is not a usable pair. The message never holds a key."""


def _walk(rows: Any, out: list[dict[str, Any]]) -> None:  # noqa: ANN401 -- parsed JSON
    if not isinstance(rows, list):
        msg = "the JSON is not a list of rows"
        raise InputError(msg)
    for row in rows:
        if not isinstance(row, dict):
            msg = "a row is not a JSON object"
            raise InputError(msg)
        out.append(row)
        if "__children" in row:
            _walk(row["__children"], out)


def convert(text: str) -> dict[str, str]:
    """The GUID-to-key pairs of the dpapi rows in ``text``; raise ``InputError`` for anything else."""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = "the input is not JSON"
        raise InputError(msg) from exc
    rows: list[dict[str, Any]] = []
    _walk(parsed, rows)

    pairs: dict[str, str] = {}
    for index, row in enumerate(rows):
        if row.get("credtype") != "dpapi":
            continue
        guid = _GUID.match(str(row.get("key_guid", "")))
        key = str(row.get("masterkey", ""))
        if not _KEY.match(key):
            key = str(row.get("masterkey(sha1)", ""))
            if not _SHA1.match(key):
                msg = f"dpapi row {index} has no 64-byte master key or SHA-1"
                raise InputError(msg)
        if guid is None:
            msg = f"dpapi row {index} has no valid key_guid"
            raise InputError(msg)
        name = guid[1].lower()
        key = key.lower()
        if pairs.setdefault(name, key) != key:
            msg = f"the GUID {name} appears with two different keys"
            raise InputError(msg)
    return pairs


def main(argv: list[str]) -> int:
    if len(argv) > 2 or (len(argv) == 2 and argv[1] in {"-h", "--help"}):  # noqa: PLR2004
        print("usage: to_secrets.py [volatility-json-file]  (standard input when omitted)", file=sys.stderr)
        return 1
    try:
        if len(argv) == 2:  # noqa: PLR2004
            with open(argv[1], encoding="utf-8") as stream:  # noqa: PTH123
                text = stream.read()
        else:
            text = sys.stdin.read()
        pairs = convert(text)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"cannot read the input: {type(exc).__name__}", file=sys.stderr)
        return 1
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    json.dump(pairs, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
