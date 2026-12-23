# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The tables that hang off ``autofill_profiles`` by ``guid``, in Web Data version 112 and earlier (ADR-0144).

``autofill_profiles`` holds one row per address. The names, e-mail addresses, phone numbers, structured street tokens and birthdates
live in side tables without a primary key, so one address can have several rows in each; ``autofill_profiles_trash`` lists the
addresses deleted on the device whose deletion was not yet synced. Each side table becomes a JSON column of the address row, and a
``guid`` that only a side table or the trash names still becomes a row, so no row of the file is dropped. A side-table row whose
``guid`` is not TEXT that can be read (a BLOB, a number, invalid UTF-8, NULL) cannot be joined to an address; it becomes a row of its
own, with a null ``guid`` and the raw ``guid`` in ``details`` as for any column (10.11「列の変換規則」).

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumの版112以前の住所」.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.runners.browser.convert import SqliteText, sqlite_value
from atoami.runners.browser.rows import W_DATABASE_UNREADABLE, W_VALUE_TYPE_MISMATCH, Fields, Read, shape

if TYPE_CHECKING:
    from collections.abc import Iterator

TRASH_TABLE = "autofill_profiles_trash"
#: The side tables and the column each fills, in the order a row that only they name takes its table from (after the trash).
SIDE_TABLES = (
    ("autofill_profile_names", "names"),
    ("autofill_profile_emails", "emails"),
    ("autofill_profile_phones", "phones"),
    ("autofill_profile_addresses", "structured_address"),
    ("autofill_profile_birthdates", "birthdates"),
)
#: Every table of the layout; a file that has none of them is not a file of this layout.
LAYOUT_TABLES = ("autofill_profiles", TRASH_TABLE, *(table for table, _ in SIDE_TABLES))


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


@dataclass(slots=True)
class _Row:
    """One row of a side table: its ``rowid``, its columns other than ``guid`` and the bytes of those that are not UTF-8."""

    rowid: int
    #: The columns by their own names, converted by the rules of a column (10.11「列の変換規則」); null where the text is not UTF-8.
    values: dict[str, object]
    #: The undecodable TEXT columns of the row, as lowercase hexadecimal.
    held: dict[str, str]
    #: What ``details`` keeps of an unusable ``guid``: the group (``undecodable_columns`` or ``mismatched_columns``) and the value.
    guid_note: tuple[str, object] | None = None


@dataclass(slots=True)
class _Table:
    """The rows of one side table: those with a usable ``guid`` grouped by it, in the order the table lists them, and the others."""

    #: The table's name as the database spells it, and the JSON column it fills (None for the trash, which has only the guid).
    name: str
    column: str | None
    rows: dict[str, list[_Row]] = field(default_factory=dict)
    #: The rows whose ``guid`` cannot join an address.
    unjoinable: list[_Row] = field(default_factory=list)
    #: False when the table could not be read to its end: a ``guid`` it does not name is then unknown, not absent from it.
    complete: bool = True


def _convert(value: object) -> tuple[object, str | None]:
    """A value of a side table by the rule of a column: text that is not UTF-8 is null and its bytes are returned as hexadecimal."""
    return sqlite_value(value, "")


def _join_key(value: object, read: Read) -> tuple[str | None, tuple[str, object] | None]:
    """The text a ``guid`` joins by, or None with what ``details`` keeps of it: only TEXT that is valid UTF-8 can be a ``guid``."""
    if value is None:
        return None, None
    if not isinstance(value, SqliteText):
        # A BLOB or number is not read as a textual guid; like any column of another storage class it is kept as it is (and reported).
        read.notes.add(W_VALUE_TYPE_MISMATCH, "column=guid", read.source.relative)
        return None, ("mismatched_columns", _convert(value)[0])
    converted, held = sqlite_value(value, "TEXT")
    if held is not None:
        return None, ("undecodable_columns", held)
    return str(converted), None


def _read_table(connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], wanted: tuple[str, str | None], read: Read) -> _Table | None:
    """A side table's rows (every column other than ``guid`` kept under its own name); None when it is not there."""
    table, column = wanted
    entry = tables.get(table)
    if entry is None:
        return None
    result = _Table(name=entry[0], column=column)
    try:
        columns = [bytes(row[1]).decode("utf-8", errors="replace") for row in connection.execute(f"PRAGMA table_info({_quote(entry[0])})")]
        guid_columns = [name for name in columns if name.lower() == "guid"]
        others = [name for name in columns if name.lower() != "guid"]
        selected = ", ".join(["rowid", *(_quote(name) for name in [*guid_columns, *others])])
        cursor = connection.execute(f"SELECT {selected} FROM {_quote(entry[0])} ORDER BY rowid")  # noqa: S608 -- every identifier goes through _quote
        while (raw := cursor.fetchone()) is not None:
            if not guid_columns:
                continue
            guid, guid_note = _join_key(raw[1], read)
            converted = {name: _convert(value) for name, value in zip(others, raw[2:], strict=True)}
            row = _Row(
                rowid=raw[0],
                values={name: value for name, (value, _) in converted.items()},
                held={name: held for name, (_, held) in converted.items() if held is not None},
                guid_note=guid_note,
            )
            if guid is None:
                result.unjoinable.append(row)
            else:
                result.rows.setdefault(guid, []).append(row)
    except sqlite3.DatabaseError as error:
        read.notes.add(W_DATABASE_UNREADABLE, f"{table}: {error}; the rows before it were kept", read.source.relative)
        result.complete = False
    return result


def _set_array(fields: Fields, column: str, table: _Table | None, rows: list[_Row] | None) -> None:
    """The JSON column of an address: null when the table is absent, ``[]`` when it has no row for the address (or is unreadable: null)."""
    if table is None or (rows is None and not table.complete):
        fields.values[column] = None
        return
    held = rows or []
    fields.values[column] = [row.values for row in held]
    for index, row in enumerate(held):
        for name, raw in row.held.items():
            fields.note("undecodable_columns", f"{column}[{index}].{name}", raw)


class Sides:
    """The side tables and the trash of one database, read once, and what they say about an address."""

    def __init__(self, connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], read: Read) -> None:
        self.trash = _read_table(connection, tables, (TRASH_TABLE, None), read)
        self.sides = [(column, _read_table(connection, tables, (table, column), read)) for table, column in SIDE_TABLES]
        #: The ``guid`` of every ``autofill_profiles`` row seen so far, which is what makes another ``guid`` an orphan.
        self.known: set[str] = set()

    def apply(self, fields: Fields) -> None:
        """Set the JSON columns and ``in_trash`` of the address whose ``guid`` is in ``fields``."""
        guid = fields.values.get("guid")
        key = guid if isinstance(guid, str) else None
        if key is not None:
            self.known.add(key)
        for column, table in self.sides:
            _set_array(fields, column, table, table.rows.get(key) if table is not None and key is not None else None)
        trash = self.trash
        if trash is None:
            fields.values["in_trash"] = None
        elif key in trash.rows:
            fields.values["in_trash"] = 1
        else:
            fields.values["in_trash"] = 0 if trash.complete else None

    def orphans(self) -> Iterator[tuple[_Table, int, str | None, _Row | None]]:
        """The rows no ``autofill_profiles`` row accounts for, table by table: ``(table, rowid, guid, row)``.

        A ``guid`` is reported once, by the first table that names it (the trash, then the side tables in their order) at its first
        ``rowid``; ``row`` is None for it. A row whose ``guid`` cannot join an address is reported as it is, with a null ``guid``.
        """
        seen = set(self.known)
        for table in (self.trash, *(table for _, table in self.sides)):
            if table is None:
                continue
            for guid, rows in table.rows.items():
                if guid not in seen:
                    seen.add(guid)
                    yield table, rows[0].rowid, guid, None
            for row in table.unjoinable:
                yield table, row.rowid, None, row


def orphan_rows(read: Read, sides: Sides, version: str | None) -> Iterator[dict[str, Any]]:
    """A row for each ``guid`` that only the trash or a side table names, and for each row that has no usable ``guid``.

    The other ``autofill_profiles`` columns are null.
    """
    for table, rowid, guid, row in sides.orphans():
        fields = Fields(db_version=version, source_table=table.name)
        fields.values["guid"] = guid
        sides.apply(fields)
        if row is not None:
            if row.guid_note is not None:
                fields.note(row.guid_note[0], "guid", row.guid_note[1])
            if table.column is None:
                fields.values["in_trash"] = 1
            else:
                _set_array(fields, table.column, table, [row])
        yield shape(read, rowid, version, fields)
