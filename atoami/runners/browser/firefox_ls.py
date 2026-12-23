# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Firefox Local Storage capability of the browser runners: one row per key of an origin's LSNG database (ADR-0122).

``storage/default/<origin>/ls/data.sqlite`` holds one ``database`` row (the origin and its maintenance) and the ``data`` rows. A value is
Snappy-compressed when ``compression_type`` is 1, then UTF-8 (``conversion_type`` 1) or raw UTF-16LE (0), as ``dom/localstorage/LSValue.cpp``
writes it.

Docs: docs/design/10-normalized-schema.md 10.11「FirefoxのLocal Storage」.
"""

from __future__ import annotations

import copy
import sqlite3
from typing import TYPE_CHECKING, Any

from atoami.runners.browser.leveldb import snappy_expand
from atoami.runners.browser.rows import (
    W_DATABASE_UNREADABLE,
    W_LOCAL_STORAGE_VALUE_UNPARSED,
    W_TABLE_ABSENT,
    Fields,
    Read,
    fill,
    shape,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_UTF16 = 0
_UTF8 = 1
_PLAIN = 0
_SNAPPY = 1
DATABASE_COLUMNS = ("origin", "usage", "last_vacuum_time", "last_vacuum_size", "last_analyze_time")
DATA_COLUMNS = ("key", "utf16_length", "conversion_type", "compression_type", "last_access_time", "value")


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _cursor(connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], name: str, wanted: tuple[str, ...]) -> sqlite3.Cursor | None:
    """A cursor over the ``wanted`` columns of table ``name`` after its rowid (a column the file lacks is NULL); None when the table is absent.

    A ``WITHOUT ROWID`` table has no rowid; its rows are numbered by the reader (the rowid column is NULL).
    """
    entry = tables.get(name)
    if entry is None:
        return None
    present = {bytes(column[1]).decode("utf-8", errors="replace").lower() for column in connection.execute(f"PRAGMA table_info({_quote(entry[0])})")}
    selected = ", ".join(_quote(column) if column in present else "NULL" for column in wanted)
    rowid = "NULL" if "WITHOUT ROWID" in entry[1].upper() else "rowid"
    return connection.execute(f"SELECT {rowid}, {selected} FROM {_quote(entry[0])}")  # noqa: S608 -- every identifier goes through _quote


def _expand(stored: bytes, compression: object) -> bytes | None:
    """The bytes of the value after decompression; None when the compression is unknown or the data does not expand."""
    if compression == _PLAIN:
        return stored
    if compression == _SNAPPY:
        return snappy_expand(stored)
    return None


def _text(expanded: bytes, conversion: object) -> str | None:
    """The script's string; None when the bytes are not valid text of the declared form."""
    try:
        if conversion == _UTF8:
            return expanded.decode("utf-8")
        return expanded.decode("utf-16-le")
    except UnicodeDecodeError:
        return None


def _value(read: Read, fields: Fields, row: tuple[Any, ...], label: str) -> None:
    """Decode the value of one ``data`` row into ``fields``; a value that cannot be read is null and reported."""
    _, _, conversion, compression, _, stored = row
    if stored is None:
        return
    if not isinstance(stored, bytes) or conversion not in (_UTF16, _UTF8):
        reason = "the value is not a BLOB" if not isinstance(stored, bytes) else f"conversion_type {conversion!r} is unknown"
    else:
        expanded = _expand(bytes(stored), compression)
        if expanded is not None:
            text = _text(expanded, conversion)
            if text is None:
                fields.note("undecodable_columns", "value", expanded.hex())
            else:
                fields.values["value"] = text
            return
        reason = f"compression_type {compression!r} is unknown or the value does not expand"
    fields.details["unparsed_value"] = bytes(stored).hex() if isinstance(stored, bytes) else str(stored)
    read.notes.add(W_LOCAL_STORAGE_VALUE_UNPARSED, f"{label} {reason}", read.source.relative)


def _database_fields(read: Read, connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], version: str | None) -> Fields:
    """The values of the one ``database`` row; an absent, empty or unreadable table leaves them null."""
    columns = {column.name: column for column in read.capability.columns}
    held = Fields(db_version=version)
    try:
        cursor = _cursor(connection, tables, "database", DATABASE_COLUMNS)
        row = cursor.fetchone() if cursor is not None else None
    except sqlite3.DatabaseError as error:
        read.notes.add(W_DATABASE_UNREADABLE, f"database: {error}", read.source.relative)
        return held
    for name, value in zip(DATABASE_COLUMNS, row[1:] if row else (), strict=False):
        fill(held, columns[name], value, source=read.source, notes=read.notes)
    return held


def firefox_ls_rows(read: Read, connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], version: str | None) -> Iterator[dict[str, Any]]:
    """The rows of the LSNG database ``read.source`` (``connection`` is a working copy of it); a read that fails midway keeps the rows before it."""
    columns = {column.name: column for column in read.capability.columns}
    held = _database_fields(read, connection, tables, version)
    try:
        cursor = _cursor(connection, tables, "data", DATA_COLUMNS)
    except sqlite3.DatabaseError as error:
        read.notes.add(W_DATABASE_UNREADABLE, f"data: {error}", read.source.relative)
        return
    if cursor is None:
        read.notes.add(W_TABLE_ABSENT, "table=data", read.source.relative)
        return
    counter = -1
    while True:
        try:
            raw = cursor.fetchone()
        except sqlite3.DatabaseError as error:
            read.notes.add(W_DATABASE_UNREADABLE, f"{error}; the rows before it were kept", read.source.relative)
            return
        if raw is None:
            return
        counter += 1
        row_id, row = (raw[0] if raw[0] is not None else counter), raw[1:]
        # Each row copies the database's diagnostics, inner dictionaries included, so one row's never reach another's.
        fields = Fields(values=dict(held.values), times=dict(held.times), details=copy.deepcopy(held.details), db_version=version)
        for name, value in zip(DATA_COLUMNS[:-1], row[:-1], strict=True):
            fill(fields, columns[name], value, source=read.source, notes=read.notes)
        _value(read, fields, row, f"key={row[0]!r}")
        yield shape(read, row_id, version, fields)
