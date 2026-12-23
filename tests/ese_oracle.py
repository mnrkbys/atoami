# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a recovered ESE database holds, for the tests of ``atoami.runners.ese_replay`` and the script that writes their fixtures.

``rows`` is every user table's rows as sorted JSON text; ``digest`` is a hash of every line of every tree, whatever
the layout of the pages. Both are compared between a database the replay made and one ``esentutl /r`` recovered.
"""

import hashlib
import json
from pathlib import Path

from dissect.database.ese import ESE

from atoami.runners.ese_replay import database, engine
from atoami.runners.ese_replay.page import FLAG_LEAF, NODE_DELETED, Page


def jsonable(value: object) -> object:
    """A column value as JSON; a long binary value is kept as its SHA-256 so the file stays small."""
    if isinstance(value, (bytes, bytearray)):
        return value.hex() if len(value) <= 32 else "sha256:" + hashlib.sha256(value).hexdigest()
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def rows(path: Path) -> dict[str, list[str]]:
    """Every user table's rows as sorted JSON text (the engine's own ``MSys*`` tables are covered by the digest of all lines)."""
    result: dict[str, list[str]] = {}
    with path.open("rb") as handle:
        ese = ESE(handle)
        for table in ese.tables():
            if table.name.lower().startswith("msys"):
                continue
            result[table.name] = sorted(
                json.dumps({name: jsonable(record.get(name)) for name in table.column_names}, sort_keys=True) for record in table.records()
            )
    return result


def lines(path: Path) -> list[tuple[int, bytes, bytes, bool]]:
    """Every line of every leaf page reachable from the catalog, whatever the layout of the pages."""
    data = path.read_bytes()
    size = database.read_header(data[:4096]).page_size  # type: ignore[union-attr]
    with path.open("rb") as handle:
        ese = ESE(handle)
        roots = {4}
        for table in ese.tables():
            roots.add(table.root_page)
            if table._long_value_record is not None:  # noqa: SLF001
                roots.add(table._long_value_record.get("ColtypOrPgnoFDP"))  # noqa: SLF001
            roots.update(index.record.get("ColtypOrPgnoFDP") for index in table.indexes)
    out: list[tuple[int, bytes, bytes, bool]] = []
    seen: set[int] = set()
    stack = sorted(roots)
    while stack:
        number = stack.pop()
        raw = data[(number + 1) * size : (number + 2) * size]
        if number in seen or not any(raw):
            continue
        seen.add(number)
        page = Page.parse(raw, number)
        if page.is_root and len(page.external_header) == 16 and not page.flags & 0x20 and page.external_header[8] & 1:
            owned = int.from_bytes(page.external_header[12:16], "little")
            stack += [owned, owned + 1]
        for line in page.lines:
            key, value = engine.line_parts(page, line)
            if page.flags & FLAG_LEAF:
                out.append((page.objid, key, value, bool(line.flags & NODE_DELETED)))
            else:
                stack.append(int.from_bytes(value[:4], "little"))
    return sorted(out)


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    for objid, key, value, deleted in lines(path):
        sha.update(f"{objid}:{key.hex()}:{value.hex()}:{int(deleted)}\n".encode())
    return sha.hexdigest()
