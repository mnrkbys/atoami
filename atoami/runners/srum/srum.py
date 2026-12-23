# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""SRUM runner that reads ``SRUDB.dat`` in-process with dissect.database.ese.

One runner serves every SRUM capability: the table catalog (``catalog.yaml``) declares the known tables, and a
database whose tables differ from it is still read (docs/design/10-normalized-schema.md 10.8, ADR-0071). The runner
writes no raw output: the database is the input itself, so the same information stays reachable without it
(docs/design/08-runner-contract.md「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import json
import math
import struct
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.common import format_utc_iso
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso, filetime_to_unix_ms
from atoami.runners.ese import Database, Notes, check_int64, find_files, guid_text, note_dirty, open_databases, read_rows, shared_dir
from atoami.runners.srum.catalog import (
    GROUP_EXTENSIONS,
    GROUP_WLAN,
    ID_MAP_CAPABILITY,
    ID_MAP_TABLE,
    IGNORED_TABLES,
    OTHER_CAPABILITY,
    SSID_COLUMN,
    TYPE_RULES,
    Column,
    SrumTable,
    load_catalog,
)
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from dissect.database.ese.table import Table

DATABASE_NAME = "srudb.dat"
E_DATABASE_INVALID = "E_PARSE_SRUM_DATABASE_INVALID"
W_DATABASE_UNREADABLE = "W_SRUM_DATABASE_UNREADABLE"
W_TABLE_UNREADABLE = "W_SRUM_TABLE_UNREADABLE"
W_TABLE_ABSENT = "W_SRUM_TABLE_ABSENT"
W_UNDECLARED_COLUMN = "W_SRUM_UNDECLARED_COLUMN"
W_UNDECLARED_TABLE = "W_SRUM_UNDECLARED_TABLE"
W_ID_UNRESOLVED = "W_SRUM_ID_UNRESOLVED"
W_HOST_VALUE_CONFLICT = "W_HOST_VALUE_CONFLICT"

_OLE_EPOCH = datetime(1899, 12, 30, tzinfo=UTC)
_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ID_TYPES = {0: "application", 1: "service", 2: "package", 3: "sid"}
_TEXT_ID_TYPES = frozenset({0, 1, 2})
_SID_TYPE = 3
_SID_HEADER = 8
_SUBAUTHORITY_SIZE = 4
_COMMON = {"AutoIncId": "auto_inc_id", "TimeStamp": "timestamp", "AppId": "app_id", "UserId": "user_id"}
_GENERIC_COMMON = frozenset(_COMMON)


@dataclass(frozen=True, slots=True)
class _IdEntry:
    """One ``SruDbIdMapTable`` row, read as 10.8「共通カラムと参照の解決」says."""

    id_type: str
    value: str | None
    blob_hex: str | None
    #: The type number when it names none of the four known kinds, so the unresolved blob can be kept.
    unknown_type: bool


# ----------------------------------------------------------------------
# Value conversion (10.8「列の変換規則」)
# ----------------------------------------------------------------------


def _iso(moment: datetime) -> str:
    return format_utc_iso(moment)


def _unix_ms(moment: datetime) -> int:
    return (moment - _UNIX_EPOCH) // timedelta(milliseconds=1)


def _ole_date(raw: int) -> datetime | None:
    """An ESE ``DateTime``: the eight bytes are a double, the days since 1899-12-30 (UTC); None when not a date."""
    days = struct.unpack("<d", struct.pack("<q", raw))[0]
    if not math.isfinite(days):
        return None
    try:
        return _OLE_EPOCH + timedelta(days=days)
    except OverflowError:
        return None


def _filetime(value: int) -> tuple[str | None, int | None]:
    return filetime_to_iso(value), filetime_to_unix_ms(value)


def _decode_utf16(raw: bytes | None) -> str | None:
    """A value written in UTF-16LE in a column of another code page; None when it is not valid UTF-16LE."""
    if raw is None:
        return None
    try:
        return raw.decode("utf-16-le").rstrip("\x00")
    except UnicodeDecodeError:
        return None


def _datetime_text(value: object) -> str | None:
    moment = _ole_date(int(value))  # type: ignore[call-overload]
    return None if moment is None else _iso(moment)


#: How a value of each kind is stored, besides the ``*_unix_ms`` companion of an instant (:func:`_unix_ms_of`).
_CONVERTERS: dict[str, Callable[[object], object]] = {
    "real": lambda value: float(value),  # type: ignore[arg-type]  # noqa: PLW0108 -- the value is a float or an int
    "datetime": _datetime_text,
    "filetime": lambda value: _filetime(int(value))[0],  # type: ignore[call-overload]
    "hex": lambda value: bytes(value).hex(),  # type: ignore[call-overload]
    "guid": guid_text,
}


def _convert(table: str, name: str, kind: str, value: object) -> object:
    """A value of kind ``kind`` as the stored value (the text of an instant, not its ``*_unix_ms`` companion)."""
    if value is None:
        return None
    if kind == "integer":
        return check_int64(table, name, int(value))  # type: ignore[call-overload]
    return _CONVERTERS.get(kind, str)(value)


def _unix_ms_of(kind: str, value: object) -> int | None:
    if value is None:
        return None
    if kind == "datetime":
        moment = _ole_date(int(value))  # type: ignore[call-overload]
        return None if moment is None else _unix_ms(moment)
    return _filetime(int(value))[1]  # type: ignore[call-overload]


def _by_ese_type(table: str, name: str, ese_type: str, value: object, raw: object) -> object:
    """A column the catalog does not declare, converted by its ESE type alone."""
    rule = TYPE_RULES.get(ese_type)
    if rule is None:
        return bytes(raw).hex() if isinstance(raw, (bytes, bytearray)) else None
    return _convert(table, name, rule[0], value)


# ----------------------------------------------------------------------
# SruDbIdMapTable (10.8「共通カラムと参照の解決」)
# ----------------------------------------------------------------------


def _blob_text(blob: bytes) -> str:
    """UTF-16LE up to the first NUL (on a 2-byte boundary)."""
    end = next((index for index in range(0, len(blob) - 1, 2) if blob[index : index + 2] == b"\x00\x00"), len(blob) - len(blob) % 2)
    return blob[:end].decode("utf-16-le", errors="replace")


def _sid(blob: bytes) -> str | None:
    """A binary SID as ``S-1-5-18``; None when the bytes are not a SID."""
    if len(blob) < _SID_HEADER:
        return None
    revision, count = blob[0], blob[1]
    if len(blob) != _SID_HEADER + _SUBAUTHORITY_SIZE * count:
        return None
    authority = int.from_bytes(blob[2:_SID_HEADER], "big")
    subauthorities = struct.unpack_from(f"<{count}I", blob, _SID_HEADER)
    return "-".join(["S", str(revision), str(authority), *map(str, subauthorities)])


def _id_entry(id_type: int, blob: bytes | None) -> _IdEntry:
    kind = _ID_TYPES.get(id_type)
    value: str | None = None
    if blob:
        if id_type in _TEXT_ID_TYPES:
            value = _blob_text(blob)
        elif id_type == _SID_TYPE:
            value = _sid(blob)
    return _IdEntry(id_type=kind or str(id_type), value=value, blob_hex=blob.hex() if blob is not None else None, unknown_type=kind is None)


# ----------------------------------------------------------------------
# Reading a database
# ----------------------------------------------------------------------


def _id_map(database: Database, notes: Notes) -> dict[int, _IdEntry]:
    """The identifiers of ``SruDbIdMapTable`` by index; an unreadable table gives what was read."""
    entries: dict[int, _IdEntry] = {}
    table = database.tables.get(ID_MAP_TABLE.upper())
    if table is None:
        notes.add(W_TABLE_ABSENT, f"table={ID_MAP_TABLE}", database.source_file)
        return entries
    failed: list[bool] = []
    for values, _ in read_rows(table, failed=failed):
        index = values.get("IdIndex")
        if index is not None:
            entries[int(index)] = _id_entry(int(values.get("IdType", 0)), values.get("IdBlob"))
    if failed:
        notes.add(W_TABLE_UNREADABLE, f"table={ID_MAP_TABLE} stopped being readable; the rows before it were kept", database.source_file)
    return entries


@dataclass(slots=True)
class _Resolver:
    """Fills ``app_name``, ``app_id_type`` and ``user_sid`` of a row from the identifier table."""

    ids: dict[int, _IdEntry]
    unresolved: int = 0
    first: str | None = None

    def resolve(self, row: dict[str, Any], details: dict[str, object]) -> None:
        app_id, user_id = row.get("app_id"), row.get("user_id")
        missing = False
        row["app_name"] = row["app_id_type"] = row["user_sid"] = None
        if app_id is not None:
            entry = self.ids.get(app_id)
            if entry is None:
                missing = True
            else:
                row["app_name"], row["app_id_type"] = entry.value, entry.id_type
                if entry.unknown_type and entry.blob_hex is not None:
                    details["unresolved_app_id_blob"] = entry.blob_hex
        if user_id is not None:
            entry = self.ids.get(user_id)
            if entry is None:
                missing = True
            elif entry.id_type == _ID_TYPES[_SID_TYPE]:
                row["user_sid"] = entry.value
        if missing:
            self.unresolved += 1


def _details(details: dict[str, object]) -> str | None:
    return json.dumps(details, ensure_ascii=False, separators=(",", ":")) if details else None


# ----------------------------------------------------------------------
# Names from host-shared values (10.8「ホスト共通の値による名前」, ADR-0075)
# ----------------------------------------------------------------------


def _provider_key(table_name: str) -> str | None:
    """The leading ``{…}`` of a table name, lower-cased: the ``srum_extensions`` key it names; None when there is none.

    The suffix a long-term aggregation table adds after the GUID (``{…}LT``) is not part of the key.
    """
    if not table_name.startswith("{"):
        return None
    end = table_name.find("}")
    return None if end < 0 else table_name[: end + 1].lower()


def _host_entry(key: str, *, group: str, context: RunContext, conflicted: dict[str, list[str]]) -> dict[str, Any] | None:
    """The value the host holds for ``key``; None when it holds none, recording it when the host's copies disagreed."""
    values = context.host_values.get(group, {})
    conflicts = values.get("conflicts", ())
    if key in conflicts:
        # A key the sources disagree on is treated as absent; the warning names it once per group (14.2「W_HOST_VALUE_CONFLICT」).
        keys = conflicted.setdefault(group, [])
        if key not in keys:
            keys.append(key)
        return None
    return values.get("entries", {}).get(key)


def _add_host_names(
    rows: Iterator[dict[str, Any]], *, context: RunContext, spec: SrumTable | None, conflicted: dict[str, list[str]]
) -> Iterator[dict[str, Any]]:
    """The rows with their host-derived name columns filled (10.8「Runnerでの使い方」); the identifier itself never changes."""
    if context.capability == OTHER_CAPABILITY:
        for row in rows:
            key = _provider_key(str(row["table_name"]))
            entry = None if key is None else _host_entry(key, group=GROUP_EXTENSIONS, context=context, conflicted=conflicted)
            row["provider_name"] = entry["name"] if entry else None
            row["provider_dll"] = entry["dll_name"] if entry else None
            yield row
    elif spec is not None and any(column.name == SSID_COLUMN for column in spec.columns):
        for row in rows:
            profile_id = row["l2_profile_id"]
            # 0 is a connection without a profile, such as wired: it references nothing (10.8「Wi-Fiのプロファイル名」).
            entry = None if profile_id in (None, 0) else _host_entry(str(profile_id), group=GROUP_WLAN, context=context, conflicted=conflicted)
            row[SSID_COLUMN] = entry["ssid"] if entry else None
            yield row
    else:
        yield from rows


# ----------------------------------------------------------------------
# Rows of one capability
# ----------------------------------------------------------------------


def _known_rows(
    database: Database,
    spec: SrumTable,
    table: Table,
    *,
    notes: Notes,
    resolver: _Resolver,
) -> Iterator[dict[str, Any]]:
    """The rows of a table the catalog declares; differences from the declaration are kept (10.8「カタログと実際のテーブルの違い」)."""
    declared = {column.source: column for column in spec.columns}
    matched: list[tuple[str, Column]] = []
    extra: list[tuple[str, str]] = []
    for ese_column in table.columns:
        column = declared.get(ese_column.name)
        if column is not None and column.ese_type == ese_column.type.name:
            matched.append((ese_column.name, column))
        else:
            extra.append((ese_column.name, ese_column.type.name))
    for name, _ in extra:
        notes.add(W_UNDECLARED_COLUMN, f"table={spec.table} column={name}", database.source_file)

    failed: list[bool] = []
    raw_columns = frozenset(
        [column.source for _, column in matched if column.utf16] + [name for name, ese_type in extra if ese_type not in TYPE_RULES]
    )
    for values, raws in read_rows(table, failed=failed, raw_columns=raw_columns):
        row: dict[str, Any] = {"source_file": database.source_file}
        for column in spec.columns:
            row[column.name] = None
            if column.unix_ms_name:
                row[column.unix_ms_name] = None
        details: dict[str, object] = {}
        undecodable = _fill_declared(row, matched, spec.table, values, raws)
        if undecodable:
            details["undecodable_columns"] = undecodable
        undeclared = {
            name: _by_ese_type(spec.table, name, ese_type, values.get(name), raws.get(name))
            for name, ese_type in extra
            if values.get(name) is not None
        }
        if undeclared:
            details["undeclared_columns"] = undeclared
        resolver.resolve(row, details)
        row["details"] = _details(details)
        yield row
    if failed:
        notes.add(W_TABLE_UNREADABLE, f"table={spec.table} stopped being readable; the rows before it were kept", database.source_file)


def _fill_declared(
    row: dict[str, Any], matched: list[tuple[str, Column]], table: str, values: dict[str, object], raws: dict[str, Any]
) -> dict[str, str]:
    """Convert the declared columns of one record into ``row``; return the UTF-16 values that could not be read, as hex."""
    undecodable: dict[str, str] = {}
    for source, column in matched:
        if column.utf16:
            raw = raws.get(source)
            row[column.name] = _decode_utf16(raw)
            if raw is not None and row[column.name] is None:
                undecodable[source] = bytes(raw).hex()
            continue
        value = values.get(source)
        row[column.name] = _convert(table, source, column.kind, value)
        if column.unix_ms_name:
            row[column.unix_ms_name] = _unix_ms_of(column.kind, value)
    return undecodable


def _id_map_rows(database: Database, ids: dict[int, _IdEntry]) -> Iterator[dict[str, Any]]:
    for index, entry in sorted(ids.items()):
        yield {
            "source_file": database.source_file,
            "id_index": index,
            "id_type": entry.id_type,
            "value": entry.value,
            "id_blob": entry.blob_hex,
        }


def _other_rows(database: Database, name: str, table: Table, *, notes: Notes, resolver: _Resolver) -> Iterator[dict[str, Any]]:
    """Every row of a table the catalog does not know: the common columns when it has them, the rest in ``details``."""
    types = {column.name: column.type.name for column in table.columns}
    failed: list[bool] = []
    raw_columns = frozenset(name for name, ese_type in types.items() if ese_type not in TYPE_RULES)
    for row_index, (values, raws) in enumerate(read_rows(table, failed=failed, raw_columns=raw_columns)):
        row: dict[str, Any] = {
            "source_file": database.source_file,
            "table_name": name,
            "provider_name": None,
            "provider_dll": None,
            "row_index": row_index,
            "timestamp": None,
            "timestamp_unix_ms": None,
            "auto_inc_id": None,
            "app_id": None,
            "user_id": None,
        }
        columns: dict[str, object] = {}
        for source, ese_type in types.items():
            value = values.get(source)
            if source in _GENERIC_COMMON and TYPE_RULES.get(ese_type, ("",))[0] in {"integer", "datetime"}:
                kind = TYPE_RULES[ese_type][0]
                target = _COMMON[source]
                row[target] = _convert(name, source, kind, value)
                if kind == "datetime":
                    row["timestamp_unix_ms"] = _unix_ms_of(kind, value)
            elif value is not None:
                columns[source] = _by_ese_type(name, source, ese_type, value, raws.get(source))
        details: dict[str, object] = {}
        resolver.resolve(row, details)
        row["details"] = _details({"columns": columns, **details})
        yield row
    if failed:
        notes.add(W_TABLE_UNREADABLE, f"table={name} stopped being readable; the rows before it were kept", database.source_file)


def _rows(context: RunContext, databases: list[Database], notes: Notes) -> Iterator[dict[str, Any]]:
    """The rows of ``context.capability`` from every database, each as its columns and ``details``."""
    capability = context.capability
    catalog = load_catalog()
    spec = catalog.by_capability(capability)
    skipped = {name.upper() for name in (ID_MAP_TABLE, *IGNORED_TABLES)}
    for database in databases:
        ids = _id_map(database, notes)
        if capability == ID_MAP_CAPABILITY:
            yield from _id_map_rows(database, ids)
            continue
        resolver = _Resolver(ids)
        if spec is not None:
            table = database.tables.get(spec.table.upper())
            if table is None:
                notes.add(W_TABLE_ABSENT, f"table={spec.table}", database.source_file)
            else:
                yield from _known_rows(database, spec, table, notes=notes, resolver=resolver)
        else:
            for table in database.user_tables():
                if table.name.upper() in skipped or catalog.by_table(table.name) is not None:
                    continue
                notes.add(W_UNDECLARED_TABLE, f"table={table.name}", database.source_file)
                yield from _other_rows(database, table.name, table, notes=notes, resolver=resolver)
        if resolver.unresolved:
            notes.add(
                W_ID_UNRESOLVED,
                "AppId or UserId has no entry in SruDbIdMapTable",
                database.source_file,
                resolver.unresolved,
            )


def _times(table: SrumTable, row: dict[str, Any]) -> list[tuple[None, str, str]]:
    """The non-empty times of a row of a pattern-B table as ``(action, timestamp, time_kind)`` (10.8「時刻を2つ以上持つ記録」)."""
    names = ("timestamp", *(column.name for column in table.time_columns))
    return [(None, row[name], name) for name in names if row[name] is not None]


def _run_srum(
    source_name: str, merge: Callable[..., Path], context: RunContext, artifact_path: Path, shape: Callable[[dict[str, Any], Notes], dict[str, Any]]
) -> Path:
    """Read the databases of ``artifact_path`` and merge the rows of ``context.capability``, each shaped by ``shape``."""
    require_input_path(artifact_path, "SRUM database")
    paths = find_files(artifact_path, lambda path: path.name.lower() == DATABASE_NAME)
    if not paths:
        msg = f"E_INPUT_NOT_FOUND: no {DATABASE_NAME} in {artifact_path}"
        raise FileNotFoundError(msg)

    notes = Notes()
    conflicted: dict[str, list[str]] = {}
    name_spec = load_catalog().by_capability(context.capability)
    with ExitStack() as stack:
        databases = open_databases(
            paths,
            artifact_path,
            stack,
            notes,
            invalid_code=E_DATABASE_INVALID,
            unreadable_code=W_DATABASE_UNREADABLE,
            shared_dir=shared_dir(artifact_path, context.output_dir),
        )
        note_dirty(databases, notes)
        records = _add_host_names(
            (
                {"_source": source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id, **shape(row, notes)}
                for row in _rows(context, databases, notes)
            ),
            context=context,
            spec=name_spec,
            conflicted=conflicted,
        )
        db_path = merge(context=context, incoming=records)
    context.warnings.extend(notes.warnings(capability=context.capability, source=source_name))
    for group, keys in sorted(conflicted.items()):
        context.warnings.append(
            f"{W_HOST_VALUE_CONFLICT}: capability={context.capability} source={source_name} group={group} count={len(keys)} first={keys[0]}"
        )
    return db_path


class SrumRunner(BaseRunner):
    """Reads ``SRUDB.dat`` of ``srum_dir`` into the flat SRUM capabilities: one table per capability."""

    supported_artifact_types = (ArtifactType.SRUM_DIR,)
    merge_operation = "srum merge"
    runner_version = 6
    host_value_groups = (GROUP_EXTENSIONS, GROUP_WLAN)

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the databases are read in-process (see module docstring).
        del tool_path
        return _run_srum(self.source_name, self._merge_and_export, context, artifact_path, lambda row, _notes: {"action": None, **row})


class SrumChildTableRunner(ChildTableRunner):
    """Reads ``SRUDB.dat`` into the pattern-B SRUM capabilities: a parent row per record, a child row per time."""

    supported_artifact_types = (ArtifactType.SRUM_DIR,)
    merge_operation = "srum merge"
    runner_version = 6
    host_value_groups = (GROUP_WLAN,)

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the databases are read in-process (see module docstring).
        del tool_path
        table = load_catalog().by_capability(context.capability)
        if table is None or not table.time_columns:
            msg = f"E_INPUT_UNSUPPORTED_TYPE: {context.capability} is not a table with two or more times in a row"
            raise ValueError(msg)
        return _run_srum(self.source_name, self._merge_and_export, context, artifact_path, lambda row, _notes: {**row, "events": _times(table, row)})


__all__ = ["SrumChildTableRunner", "SrumRunner"]
