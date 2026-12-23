# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What the SQLite and JSON readers of the browser runners share: the files to read and how a row is shaped.

Docs: docs/design/10-normalized-schema.md 10.11「共通カラム」「列の変換規則」.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from atoami.runners.browser.convert import Instant, convert_time, sqlite_mismatch, sqlite_value
from atoami.runners.browser.indexeddb_keys import dumps

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.runners.browser.catalog import BrowserCapability, Column
    from atoami.runners.browser.decrypt import ChromiumDecryptor, FirefoxDecryptor
    from atoami.runners.browser.profiles import Profile
    from atoami.runners.ese import Notes

W_DATABASE_UNREADABLE = "W_BROWSER_DATABASE_UNREADABLE"
W_JSON_INVALID = "W_BROWSER_JSON_INVALID"
W_TABLE_ABSENT = "W_BROWSER_TABLE_ABSENT"
W_UNDECLARED_COLUMN = "W_BROWSER_UNDECLARED_COLUMN"
W_VALUE_TYPE_MISMATCH = "W_BROWSER_VALUE_TYPE_MISMATCH"
W_SESSION_INVALID = "W_BROWSER_SESSION_INVALID"
W_SESSION_ENCRYPTED = "W_BROWSER_SESSION_ENCRYPTED"
W_BOOKMARKS_ENCRYPTED = "W_BROWSER_BOOKMARKS_ENCRYPTED"
W_SESSION_UNKNOWN_COMMAND = "W_BROWSER_SESSION_UNKNOWN_COMMAND"
W_SESSION_COMMAND_UNPARSED = "W_BROWSER_SESSION_COMMAND_UNPARSED"
W_LEVELDB_INVALID = "W_BROWSER_LEVELDB_INVALID"
W_INDEXEDDB_VALUE_UNPARSED = "W_BROWSER_INDEXEDDB_VALUE_UNPARSED"
W_CACHE_INVALID = "W_BROWSER_CACHE_INVALID"
W_INDEX_DAT_INVALID = "W_BROWSER_INDEX_DAT_INVALID"
W_PAGE_STATE_UNPARSED = "W_BROWSER_PAGE_STATE_UNPARSED"
W_LOCAL_STORAGE_VALUE_UNPARSED = "W_BROWSER_LOCAL_STORAGE_VALUE_UNPARSED"


@dataclass(frozen=True, slots=True)
class Source:
    """One file to read for the capability and the profile it belongs to."""

    path: Path
    relative: str
    profile: Profile
    #: The artifact's root, which a file must stay inside to be read.
    artifact: Path


@dataclass(frozen=True, slots=True)
class Read:
    """What reading one file needs besides the file itself: the capability, the file and where warnings go."""

    capability: BrowserCapability
    source: Source
    notes: Notes
    #: The decryptor of a run with ``--secrets``; ``None`` otherwise and for a capability that decrypts nothing.
    decryptor: ChromiumDecryptor | FirefoxDecryptor | None = None


@dataclass(slots=True)
class Fields:
    """What is known about one row before it is shaped for the capability: converted values, instants and the extras."""

    values: dict[str, object] = field(default_factory=dict)
    times: dict[str, Instant] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    #: The version of the file the row is read from, which picks the time format a column declares for older files.
    db_version: str | None = None
    #: The table of the row, for a capability whose rows name it (``source_table``, ADR-0144).
    source_table: str | None = None

    def note(self, group: str, name: str, value: object) -> None:
        self.details.setdefault(group, {})[name] = value


def stored(value: object) -> object:
    """A value as it is kept in ``details`` when it could not be converted: text as text, bytes as hexadecimal."""
    converted, held = sqlite_value(value, "")
    return held if held is not None else converted


def shape(read: Read, row_id: int, db_version: str | None, fields: Fields, *, profile: str | None = None) -> dict[str, Any]:
    """The record of one row: the common columns, the catalog's columns, and for pattern B its times as events.

    ``profile`` replaces the profile's own name for a row that names its profile itself (``chromium_profiles``).
    """
    capability, source = read.capability, read.source
    record: dict[str, Any] = {
        "action": None,
        "browser": source.profile.browser,
        "profile": source.profile.name if profile is None else profile,
        "source_file": source.relative,
        "db_version": db_version,
        "row_id": row_id,
    }
    if capability.has_source_table:
        record["source_table"] = fields.source_table
    events: list[tuple[None, str, str]] = []
    for column in capability.columns:
        if column.is_time:
            instant = fields.times.get(column.name)
            if capability.multi_time:
                if instant is not None:
                    events.append((None, instant.text, column.name))
            else:
                record[column.name] = instant.text if instant else None
                record[f"{column.name}_unix_ms"] = instant.unix_ms if instant else None
        else:
            record[column.name] = fields.values.get(column.name)
    if capability.multi_time:
        record["events"] = events
    record["details"] = dumps(fields.details) if fields.details else None
    return record


def fill_time(fields: Fields, column: Column, value: object) -> None:
    """Convert the value of a time column into ``fields``; a value that is not a time is kept in ``details``.

    The file's version in ``fields`` selects the older encoding a column declares with ``time_before`` (10.11「カタログ」).
    """
    instant, unconvertible = convert_time(value, column.time_format(fields.db_version))  # type: ignore[arg-type]
    if unconvertible:
        fields.note("unconvertible_times", column.name, stored(value))
    elif instant is not None:
        fields.times[column.name] = instant


def fill(fields: Fields, column: Column, value: object, *, source: Source, notes: Notes) -> None:
    """Convert one SQLite value of a declared column into ``fields`` (10.11「列の変換規則」「カタログと実際のファイルの違い」)."""
    if value is None:
        return
    if column.time is not None:
        fill_time(fields, column, value)
        return
    converted, held = sqlite_value(value, column.declared_type)
    if sqlite_mismatch(value, column.declared_type):
        fields.note("mismatched_columns", column.name, converted if held is None else held)
        notes.add(W_VALUE_TYPE_MISMATCH, f"column={column.name}", source.relative)
    elif held is not None:
        fields.note("undecodable_columns", column.name, held)
    else:
        fields.values[column.name] = converted


def fill_undeclared(fields: Fields, name: str, value: object) -> None:
    """A column the catalog does not declare, kept in ``details`` by the same conversion rules."""
    if value is None:
        return
    converted, held = sqlite_value(value, "")
    if held is not None:
        fields.note("undecodable_columns", name, held)
    else:
        fields.note("undeclared_columns", name, converted)
