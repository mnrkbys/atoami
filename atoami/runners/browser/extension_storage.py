# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The extension storage capability of the browser runners: one row per LevelDB record of an extension's storage area (ADR-0098).

A directory is one extension's ``chrome.storage`` area (``extensions/browser/api/storage/value_store_util.cc``, commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``): its name is the extension's id, the directory above it names the area, a key is the
name of a setting in UTF-8 and a value is the JSON text ``base::JSONWriter`` wrote, which is stored as written.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのExtension Storage」.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

from atoami.runners.browser.dom_storage import Scan, directory_files
from atoami.runners.browser.rows import Fields, Read, shape

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

#: The directories that hold the areas, and the area each one is (``value_store_util.cc``).
AREAS = {
    "Local Extension Settings": "local",
    "Sync Extension Settings": "sync",
    "Managed Extension Settings": "managed",
    "Local App Settings": "local_app",
    "Sync App Settings": "sync_app",
}


#: The directories that are one store of their own (``extensions::StateStore``, ``state_store.cc``), keyed ``<extension id>.<name>``.
STATE_AREAS = {"Extension State": "state", "Extension Rules": "rules", "Extension Scripts": "scripts"}
_ID_LENGTH = 32


def _split_state_key(key: str) -> tuple[str, str] | None:
    """``<extension id>.<name>`` as the id and the name; None when the key does not begin with an id (32 letters a to p) and a dot."""
    identifier, dot, name = key.partition(".")
    if dot and len(identifier) == _ID_LENGTH and all("a" <= letter <= "p" for letter in identifier):
        return identifier, name
    return None


def _utf8(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def extension_storage_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the records of the storage area of the extension directory ``read.source``."""
    scan = Scan(read, directory_files(read))
    scan.newest()
    state_area = STATE_AREAS.get(read.source.path.name)
    area = state_area or AREAS.get(read.source.path.parent.name)
    extension_id = None if state_area else read.source.path.name
    reads: dict[Path, Read] = {}
    for path, record in scan.records():
        file_read = reads.get(path)
        if file_read is None:
            file_read = reads[path] = Read(read.capability, dataclasses.replace(read.source, path=path, relative=scan.relative[path]), read.notes)
        fields = Fields()
        fields.values.update(area=area, extension_id=extension_id)
        key = _utf8(record.key)
        split = None if key is None or state_area is None else _split_state_key(key)
        if key is None or (state_area is not None and split is None):
            fields.values.update(record_kind="other", raw_key=record.key.hex())
        elif split is not None:
            fields.values.update(record_kind="setting", extension_id=split[0], key=split[1])
        else:
            fields.values.update(record_kind="setting", key=key)
        if record.value is not None:
            text = _utf8(record.value)
            if text is None:
                fields.note("undecodable_columns", "value", record.value.hex())
            else:
                fields.values["value"] = text
        fields.values.update(
            record_offset=record.offset,
            sequence=record.sequence,
            operation=record.operation,
            is_latest=int(scan.latest.get(record.key) == record.sequence),
        )
        yield shape(file_read, record.row_id, None, fields)
