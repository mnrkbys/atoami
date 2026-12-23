# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Internet Explorer ``WebCacheV*.dat`` capabilities of the browser runners (ADR-0160).

``WebCacheV01.dat`` is an ESE database that Internet Explorer 10 and 11, legacy Edge and the apps that use WinINet write. Its ``Containers``
table names the ``Container_<id>`` tables; ``CookieEntryEx_<n>`` and ``HstsEntryEx_<n>`` hold cookies and HSTS entries. A database that was not
shut down cleanly is read from a copy with its transaction logs applied, shared with the other capabilities and runs (``_ese/``, ADR-0080).

Docs: docs/design/10-normalized-schema.md 10.11「Internet ExplorerのWebCacheとindex.dat」.
"""

from __future__ import annotations

import re
from contextlib import ExitStack
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import OperationCanceledError
from atoami.runners.browser.msiecf import local_time
from atoami.runners.browser.rows import (
    W_DATABASE_UNREADABLE,
    W_TABLE_ABSENT,
    W_UNDECLARED_COLUMN,
    W_VALUE_TYPE_MISMATCH,
    Fields,
    Read,
    fill_time,
    shape,
)
from atoami.runners.ese import Database, note_dirty, open_databases, read_rows

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from dissect.database.ese.table import Table

    from atoami.runners.browser.catalog import Column

ENTRIES = "ie_webcache_entries"
COOKIES = "ie_webcache_cookies"
HSTS = "ie_webcache_hsts"
CONTAINERS_TABLE = "Containers"
#: The tables each capability reads besides ``Containers`` (the tables of the other capabilities are not read, nor are the ones ADR-0160 leaves out).
_TABLE_NAMES = {COOKIES: re.compile(r"cookieentryex_\d+", re.IGNORECASE), HSTS: re.compile(r"hstsentryex_\d+", re.IGNORECASE)}
#: The containers whose ``ModifiedTime`` is the host's local time: the daily and weekly history (10.11「WebCacheのエントリ」).
LOCAL_HISTORY_PREFIX = "mshist01"
DOWNLOAD_CONTAINER = "iedownload"
#: The columns of an ``iedownload`` ``ResponseHeaders``' last five strings, from the last: the saved path, the source URL and the temporary file
#: are the same in every layout; the fourth and fifth are named by the shape of the fourth (ADR-0179).
_DOWNLOAD_COLUMNS = ("download_target_path", "download_url", "download_temp_path")
#: How many of the last strings are read: the three above, and the two before them that the shape of the fourth names.
_DOWNLOAD_STRINGS = 5
_ALL_DOWNLOAD = ("download_referrer", "download_mime_type", "download_publisher", *_DOWNLOAD_COLUMNS)
#: ``<type>/<subtype>``, each a token of letters, digits and ``!#$&^_.+-`` starting with a letter or digit, then optional ``;`` parameters.
_MIME_SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*(?:;.*)?", re.DOTALL)
#: ``<scheme>://``, the scheme a letter followed by letters, digits and ``+.-``.
_URL_SHAPE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
#: The column every ``Container_<id>`` row repeats: ``container_id`` comes from the ``Containers`` row, so the row's own value (null in an empty record) is not read.
_CONTAINER_ID = "ContainerId"
#: The cookie columns that hold NUL-ended bytes of UTF-8.
_NUL_ENDED = ("Name", "Value")


def download_columns(raw: bytes) -> dict[str, str | None]:
    """The six ``download_*`` columns of an ``iedownload`` row from its ``ResponseHeaders``; all None when there are fewer than five strings.

    The value is a fixed head followed by NUL-ended UTF-16LE strings with no public description. It is read from the start as UTF-16LE (an odd
    last byte is dropped) and cut at the NULs; the last five strings are the columns. The fourth and fifth are named by the shape of the fourth,
    not by the container (10.11「WebCacheのエントリ」, ADR-0179); values are never changed.
    """
    text = raw[: len(raw) - len(raw) % 2].decode("utf-16-le", errors="replace")
    elements = text.split("\0")
    while elements and elements[-1] == "":
        elements.pop()
    columns = dict.fromkeys(_ALL_DOWNLOAD)
    if len(elements) >= _DOWNLOAD_STRINGS:
        fifth, fourth, *last_three = elements[-_DOWNLOAD_STRINGS:]
        columns.update(zip(_DOWNLOAD_COLUMNS, reversed(last_three), strict=True))
        if _MIME_SHAPE.fullmatch(fourth):
            columns.update(download_mime_type=fourth, download_referrer=fifth)
        elif _URL_SHAPE.match(fourth):
            columns.update(download_referrer=fourth, download_publisher=fifth)
        elif fourth == "" and _URL_SHAPE.match(fifth):
            columns.update(download_referrer=fifth)
    return columns


def _nul_ended(raw: bytes) -> tuple[str | None, str | None]:
    """A cookie name or value: the bytes without the last NUL, as UTF-8; ``(None, hex)`` when they are not UTF-8."""
    body = raw[:-1] if raw.endswith(b"\0") else raw
    try:
        return body.decode("utf-8"), None
    except UnicodeDecodeError:
        return None, raw.hex()


def _plain(value: object) -> object:
    """An ESE value as something ``details`` can hold."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return value if value is None or isinstance(value, (int, float, str)) else str(value)


class _TableReader:
    """Converts the rows of one table of one database into browser rows."""

    def __init__(self, read: Read, database: Database) -> None:
        self.read = read
        self.database = database
        self.by_source = {column.source: column for column in read.capability.columns if column.source is not None}

    def _fill(self, fields: Fields, column: Column, value: object) -> None:
        """A declared column's value; a value of another kind than the declaration is kept in ``details`` (10.11「カタログと実際のファイルの違い」)."""
        if value is None:
            return
        if column.time is not None:
            fill_time(fields, column, value)
            return
        kind, name = column.declared_type, column.name
        if isinstance(value, bool):
            value = int(value)
        if kind == "INTEGER" and isinstance(value, int):
            fields.values[name] = value
        elif kind == "REAL" and isinstance(value, (int, float)):
            fields.values[name] = float(value)
        elif kind == "TEXT" and isinstance(value, str):
            fields.values[name] = value
        elif kind == "BLOB" and isinstance(value, (bytes, bytearray)):
            fields.values[name] = bytes(value).hex()
        else:
            fields.note("mismatched_columns", name, _plain(value))
            self.read.notes.add(W_VALUE_TYPE_MISMATCH, f"column={name}", self.read.source.relative)

    def _cookie_text(self, fields: Fields, column: Column, value: object) -> None:
        if isinstance(value, (bytes, bytearray)):
            text, held = _nul_ended(bytes(value))
            if held is not None:
                fields.note("undecodable_columns", column.name, held)
            else:
                fields.values[column.name] = text
        else:
            self._fill(fields, column, value)

    def _value(self, fields: Fields, name: str, value: object, container: str | None) -> None:
        """One value of a record: a declared column converted, an undeclared one kept in ``details``."""
        column = self.by_source.get(name)
        if name == _CONTAINER_ID and self.read.capability.capability == ENTRIES:
            return
        if column is None:
            if value is not None:
                fields.note("undeclared_columns", name, _plain(value))
        elif self.read.capability.capability == COOKIES and name in _NUL_ENDED:
            self._cookie_text(fields, column, value)
        elif container is not None and name == "ModifiedTime" and container.lower().startswith(LOCAL_HISTORY_PREFIX):
            self._local_modified(fields, value)
        else:
            self._fill(fields, column, value)

    def rows(self, table: Table, table_name: str, derived: dict[str, object], *, container: str | None = None) -> Iterator[dict[str, Any]]:
        """The rows of ``table`` in the order they are read, numbered from 0; ``derived`` are the values of the columns the table does not hold."""
        read = self.read
        derived_names = {column.name for column in read.capability.columns if column.source is None}
        for name in (column.name for column in table.columns):
            if name not in self.by_source and not (name == _CONTAINER_ID and read.capability.capability == ENTRIES):
                read.notes.add(W_UNDECLARED_COLUMN, f"table={table_name} column={name}", read.source.relative)
        failed: list[bool] = []
        for row_id, (values, _) in enumerate(read_rows(table, failed=failed)):
            fields = Fields(source_table=table_name)
            fields.values.update({name: value for name, value in derived.items() if name in derived_names})
            for name, value in values.items():
                self._value(fields, name, value, container)
            if container is not None and container.lower() == DOWNLOAD_CONTAINER:
                raw = values.get("ResponseHeaders")
                fields.values.update(download_columns(bytes(raw)) if isinstance(raw, (bytes, bytearray)) else {})
            yield shape(read, row_id, None, fields)
        if failed:
            read.notes.add(W_DATABASE_UNREADABLE, f"table={table_name} stopped being readable; the rows before it were kept", read.source.relative)

    @staticmethod
    def _local_modified(fields: Fields, value: object) -> None:
        """The ``ModifiedTime`` of a daily or weekly history container is local: kept as the calendar time it counts, with no time on the UTC axis."""
        if value is None or isinstance(value, bool) or not isinstance(value, int):
            fields.note("unconvertible_times", "local_modified_time", _plain(value))
            return
        text = local_time(value)
        if text is not None:
            fields.values["local_modified_time"] = text
        elif value != 0:
            fields.note("unconvertible_times", "local_modified_time", value)


def _containers(database: Database, read: Read) -> Iterator[tuple[dict[str, object], Table]]:
    """Each container the ``Containers`` table names, with the ``Container_<id>`` table it has; a container without a table is skipped."""
    table = database.tables.get(CONTAINERS_TABLE.upper())
    if table is None:
        read.notes.add(W_TABLE_ABSENT, f"table={CONTAINERS_TABLE}", read.source.relative)
        return
    failed: list[bool] = []
    for values, _ in read_rows(table, failed=failed):
        number = values.get("ContainerId")
        if isinstance(number, int) and not isinstance(number, bool):
            container_table = database.tables.get(f"CONTAINER_{number}")
            if container_table is not None:
                yield values, container_table
    if failed:
        read.notes.add(W_DATABASE_UNREADABLE, f"table={CONTAINERS_TABLE} stopped being readable; the rows before it were kept", read.source.relative)


def _entry_rows(reader: _TableReader, database: Database) -> Iterator[dict[str, Any]]:
    for values, table in _containers(database, reader.read):
        name = values.get("Name")
        number = values.get("ContainerId")
        derived = {
            "container_id": number if isinstance(number, int) and not isinstance(number, bool) else None,
            "container_name": name if isinstance(name, str) else None,
            "container_directory": values.get("Directory"),
            "partition_id": values.get("PartitionId"),
        }
        yield from reader.rows(table, table.name, derived, container=name if isinstance(name, str) else "")


def _numbered_tables(database: Database, capability: str) -> list[Table]:
    """The tables of ``capability`` by their number, so the order does not depend on how the database lists them."""
    pattern = _TABLE_NAMES[capability]
    found = [table for upper, table in database.tables.items() if pattern.fullmatch(upper)]
    return sorted(found, key=lambda table: int(table.name.rsplit("_", 1)[1]))


def webcache_rows(read: Read, shared: Path | None) -> Iterator[dict[str, Any]]:
    """The rows of one ``WebCacheV*.dat`` for ``read.capability``; a file that is not an ESE database gives none and ``W_BROWSER_DATABASE_UNREADABLE``."""
    with ExitStack() as stack:
        try:
            [database] = open_databases(
                [read.source.path],
                read.source.artifact,
                stack,
                read.notes,
                invalid_code="E_PARSE_BROWSER_WEBCACHE_INVALID",
                unreadable_code=W_DATABASE_UNREADABLE,
                shared_dir=shared,
            )
        except OperationCanceledError:
            raise  # a request to stop is the operation's, not an unreadable file
        except RuntimeError:
            read.notes.add(W_DATABASE_UNREADABLE, "the file could not be opened as an ESE database", read.source.relative)
            return
        note_dirty([database], read.notes)
        reader = _TableReader(read, database)
        if read.capability.capability == ENTRIES:
            yield from _entry_rows(reader, database)
            return
        for table in _numbered_tables(database, read.capability.capability):
            yield from reader.rows(table, table.name, {})
