# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""UAL runners that read the ``.mdb`` files of ``Sum`` in-process with dissect.database.ese.

``UalChildTableRunner`` writes the four pattern-B capabilities (a table row is the parent, each time it holds a child:
the daily access counts of ``CLIENTS`` among them) and ``UalRunner`` the two pattern-A ones (ADR-0073). The rows and the rules behind them are in
docs/design/10-normalized-schema.md 10.9 (ADR-0072). Neither runner writes raw output: the databases are the input
itself, so the same information stays reachable without it
(docs/design/08-runner-contract.md「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import calendar
import ipaddress
import json
import re
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.common import format_utc_iso, unwrap_ipv4_mapped
from atoami.runners.disk.ntfs_logfile.events import filetime_to_iso, filetime_to_unix_ms
from atoami.runners.ese import Database, Notes, check_int64, find_files, guid_text, note_dirty, open_databases, read_rows, shared_dir
from atoami.runners.memory.catalog.model import snake_case
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

E_DATABASE_INVALID = "E_PARSE_UAL_DATABASE_INVALID"
W_DATABASE_UNREADABLE = "W_UAL_DATABASE_UNREADABLE"
W_TABLE_UNREADABLE = "W_UAL_TABLE_UNREADABLE"
W_UNDECLARED_COLUMN = "W_UAL_UNDECLARED_COLUMN"
W_UNDECLARED_TABLE = "W_UAL_UNDECLARED_TABLE"
W_ROLE_UNRESOLVED = "W_UAL_ROLE_UNRESOLVED"
W_DAY_UNPLACED = "W_UAL_DAY_UNPLACED"

DATABASE_SUFFIX = ".mdb"
CLIENTS = "CLIENTS"
SYSTEM_IDENTITY = "SYSTEM_IDENTITY"
ROLE_IDS = "ROLE_IDS"
DAYS_PER_YEAR = 366
_SIGNED_16_LIMIT = 1 << 15
_UNSIGNED_16 = 1 << 16

_DAY_COLUMNS = {f"Day{day}": "UnsignedShort" for day in range(1, DAYS_PER_YEAR + 1)}

#: The tables 10.9 declares, with the ESE type of each column. A column the table lacks gives null; a column that is
#: not listed, or has another type, goes to ``details.undeclared_columns``.
_TABLE_COLUMNS: dict[str, dict[str, str]] = {
    CLIENTS: {
        "RoleGuid": "GUID",
        "TenantId": "GUID",
        "TotalAccesses": "UnsignedLong",
        "InsertDate": "DateTime",
        "LastAccess": "DateTime",
        "Address": "Binary",
        "AuthenticatedUserName": "LongText",
        "ClientName": "LongText",
        **_DAY_COLUMNS,
    },
    "ROLE_ACCESS": {"RoleGuid": "GUID", "FirstSeen": "DateTime", "LastSeen": "DateTime"},
    "DNS": {"LastSeen": "DateTime", "Address": "LongText", "HostName": "LongText"},
    "VIRTUALMACHINES": {
        "VmGuid": "GUID",
        "BIOSGuid": "GUID",
        "CreationTime": "DateTime",
        "LastSeenActive": "DateTime",
        "SerialNumber": "LongText",
    },
    SYSTEM_IDENTITY: {
        "CreationTime": "DateTime",
        "PhysicalProcessorCount": "UnsignedByte",
        "CoresPerPhysicalProcessor": "UnsignedByte",
        "LogicalProcessorsPerPhysicalProcessor": "UnsignedByte",
        "MaximumMemory": "LongLong",
        "OSMajor": "UnsignedByte",
        "OSMinor": "UnsignedByte",
        "OSBuildNumber": "UnsignedShort",
        "OSPlatformId": "UnsignedShort",
        "ServicePackMajor": "UnsignedByte",
        "ServicePackMinor": "UnsignedByte",
        "OSSuiteMask": "UnsignedShort",
        "OSProductType": "UnsignedByte",
        "OSCurrentTimeZone": "UnsignedShort",
        "OSDaylightInEffect": "Bit",
        "SystemManufacturer": "LongText",
        "SystemProductName": "LongText",
        "SystemSMBIOSUUID": "LongText",
        "SystemSerialNumber": "LongText",
        "SystemDNSHostName": "LongText",
        "SystemDomainName": "LongText",
        "OSSerialNumber": "LongText",
        "OSCountryCode": "LongText",
        "OSLastBootUpTime": "LongText",
    },
    "CHAINED_DATABASES": {"Year": "UnsignedShort", "FileName": "Text"},
    ROLE_IDS: {"RoleGuid": "GUID", "ProductName": "LongText", "RoleName": "LongText"},
}
_KNOWN_TABLES = frozenset(_TABLE_COLUMNS)

#: The pattern-A capabilities: their table, and the kind of database it sits in ("year" or "identity").
_PATTERN_A: dict[str, tuple[str, str]] = {
    "ual_dns": ("DNS", "year"),
    "ual_chained_databases": ("CHAINED_DATABASES", "identity"),
}
#: The pattern-B capabilities: their table, the kind of database it sits in, and the table's times as
#: ``(column, time_kind, action)`` (10.9, ADR-0073). ``ual_client_access`` also has the days of its ``Day`` columns.
_PATTERN_B: dict[str, tuple[str, str, tuple[tuple[str, str, str | None], ...]]] = {
    "ual_client_access": (
        CLIENTS,
        "year",
        (("InsertDate", "insert_date", "ACCESS"), ("LastAccess", "last_access", "ACCESS")),
    ),
    "ual_role_access": ("ROLE_ACCESS", "year", (("FirstSeen", "first_seen", "ACCESS"), ("LastSeen", "last_seen", "ACCESS"))),
    "ual_virtual_machines": (
        "VIRTUALMACHINES",
        "year",
        (("CreationTime", "creation_time", "CREATE"), ("LastSeenActive", "last_seen_active", None)),
    ),
    "ual_system_identity": (
        SYSTEM_IDENTITY,
        "identity",
        (("CreationTime", "creation_time", None), ("OSLastBootUpTime", "os_last_boot_up_time", None)),
    ),
}
_ROLE_CAPABILITIES = frozenset({"ual_client_access", "ual_role_access"})


def _table_of(capability: str) -> tuple[str, str]:
    """The table a capability is read from and the kind of database it sits in ("year" or "identity")."""
    return _PATTERN_B[capability][:2] if capability in _PATTERN_B else _PATTERN_A[capability]


_INTEGER_TYPES = frozenset({"Bit", "UnsignedByte", "Short", "UnsignedShort", "Long", "UnsignedLong", "LongLong", "Currency"})
_TEXT_TYPES = frozenset({"Text", "LongText"})
_BINARY_TYPES = frozenset({"Binary", "LongBinary"})
_REAL_TYPES = frozenset({"IEEESingle", "IEEEDouble"})
_KNOWN_TYPES = _INTEGER_TYPES | _TEXT_TYPES | _BINARY_TYPES | _REAL_TYPES | {"DateTime", "GUID"}

#: ``20210605044708.644043-420``: the WMI date-time; the last field is the offset from UTC in minutes.
_WMI_TIME = re.compile(r"^(\d{14})\.(\d{6})([+-]\d{3})$")

# ----------------------------------------------------------------------
# Value conversion (10.9「列の変換規則」「アドレス」)
# ----------------------------------------------------------------------


def _instant(filetime: object) -> tuple[str | None, int | None]:
    """A FILETIME as UTC ISO 8601 text and epoch milliseconds; 0 is null."""
    if not filetime:
        return None, None
    value = int(filetime)  # type: ignore[call-overload]
    return filetime_to_iso(value), filetime_to_unix_ms(value)


def _by_type(table: str, column: str, ese_type: str, value: object, raw: object) -> object:
    """A column converted by its ESE type alone: what a column the code does not declare is stored as."""
    if ese_type in _INTEGER_TYPES:
        return check_int64(table, column, int(value))  # type: ignore[call-overload]
    convert = _CONVERTERS.get(ese_type)
    if convert is not None:
        return convert(value)
    return bytes(raw).hex() if isinstance(raw, (bytes, bytearray)) else None


def _real(value: object) -> float:
    return float(value)  # type: ignore[arg-type]


def _hex(value: object) -> str:
    return bytes(value).hex()  # type: ignore[call-overload]


#: How a value of each other ESE type is stored (integers are checked against 64 bits, :func:`check_int64`).
_CONVERTERS: dict[str, Callable[[object], object]] = {
    "DateTime": lambda value: _instant(value)[0],
    "GUID": guid_text,
    **dict.fromkeys(_TEXT_TYPES, str),
    **dict.fromkeys(_BINARY_TYPES, _hex),
    **dict.fromkeys(_REAL_TYPES, _real),
}


def _client_address(raw: object) -> tuple[str | None, str | None]:
    """``CLIENTS.Address``: the address text and, when the spelling changed, the original bytes as hex."""
    if raw is None:
        return None, None
    data = bytes(raw)  # type: ignore[call-overload]
    if len(data) in {4, 16}:
        text = str(ipaddress.ip_address(data))
        address = unwrap_ipv4_mapped(text)
        return address, (data.hex() if address != text else None)
    return data.hex(), None


def _signed_time_zone(value: int) -> int:
    """``OSCurrentTimeZone``: the offset in minutes from UTC, stored as an unsigned 16-bit value."""
    return value - _UNSIGNED_16 if value >= _SIGNED_16_LIMIT else value


def _boot_time(text: str) -> tuple[str | None, int | None]:
    """``OSLastBootUpTime`` as UTC: the WMI date-time minus its offset; null for a value of another shape."""
    match = _WMI_TIME.match(text)
    if match is None:
        return None, None
    try:
        local = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S%f").replace(tzinfo=UTC)
    except ValueError:
        return None, None
    moment = local - timedelta(minutes=int(match.group(3)))
    return format_utc_iso(moment), (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


# ----------------------------------------------------------------------
# Reading the databases
# ----------------------------------------------------------------------


@dataclass(slots=True)
class _Scan:
    """The opened databases of an artifact, by the table that decides their kind (10.9「データベースとテーブル」)."""

    year: list[Database]
    identity: list[Database]


def _scan(artifact_path: Path, notes: Notes, stack: ExitStack, output_dir: Path) -> _Scan:
    require_input_path(artifact_path, "UAL database")
    paths = find_files(artifact_path, lambda path: path.suffix.lower() == DATABASE_SUFFIX)
    if not paths:
        msg = f"E_INPUT_NOT_FOUND: no {DATABASE_SUFFIX} file in {artifact_path}"
        raise FileNotFoundError(msg)
    databases = open_databases(
        paths,
        artifact_path,
        stack,
        notes,
        invalid_code=E_DATABASE_INVALID,
        unreadable_code=W_DATABASE_UNREADABLE,
        shared_dir=shared_dir(artifact_path, output_dir),
    )
    scan = _Scan(year=[], identity=[])
    for database in databases:
        if CLIENTS in database.tables:
            scan.year.append(database)
        if SYSTEM_IDENTITY in database.tables:
            scan.identity.append(database)
        if CLIENTS not in database.tables and SYSTEM_IDENTITY not in database.tables:
            notes.add(W_DATABASE_UNREADABLE, f"the database holds neither {CLIENTS} nor {SYSTEM_IDENTITY}", database.source_file)
    return scan


def _note_read(databases: list[Database], notes: Notes) -> None:
    """Note what is true of the databases a run reads: the dirty ones, and the tables 10.9 does not know."""
    note_dirty(databases, notes)
    for database in databases:
        for table in database.user_tables():
            if table.name.upper() not in _KNOWN_TABLES:
                notes.add(W_UNDECLARED_TABLE, f"table={table.name}", database.source_file)


def _scan_table(database: Database, name: str, notes: Notes) -> Iterator[tuple[dict[str, Any], dict[str, object]]]:
    """The rows of one table as (the declared columns' values, the other columns' converted values); null columns are absent."""
    table = database.tables.get(name.upper())
    if table is None:
        return
    declared = _TABLE_COLUMNS[name]
    matched = {column.name for column in table.columns if declared.get(column.name) == column.type.name}
    extra = {column.name: column.type.name for column in table.columns if column.name not in matched}
    for column in extra:
        notes.add(W_UNDECLARED_COLUMN, f"table={name} column={column}", database.source_file)
    raw_columns = frozenset(column for column, ese_type in extra.items() if ese_type not in _KNOWN_TYPES)
    failed: list[bool] = []
    for values, raws in read_rows(table, failed=failed, raw_columns=raw_columns):
        undeclared = {
            column: _by_type(name, column, ese_type, values[column], raws.get(column)) for column, ese_type in extra.items() if column in values
        }
        yield {column: value for column, value in values.items() if column in matched}, undeclared
    if failed:
        notes.add(W_TABLE_UNREADABLE, f"table={name} stopped being readable; the rows before it were kept", database.source_file)


def _roles(identity: list[Database], notes: Notes) -> dict[str, tuple[str | None, str | None]]:
    """``ROLE_IDS`` of the identity databases in ``source_file`` order, the first name found for a GUID winning."""
    roles: dict[str, tuple[str | None, str | None]] = {}
    for database in sorted(identity, key=lambda candidate: candidate.source_file):
        for values, _ in _scan_table(database, ROLE_IDS, notes):
            if "RoleGuid" in values:
                roles.setdefault(guid_text(values["RoleGuid"]), (values.get("RoleName"), values.get("ProductName")))
    return roles


@dataclass(slots=True)
class _Env:
    """What a row is built with: the role names of the artifact's ``SystemIdentity.mdb`` and the run's warnings."""

    roles: dict[str, tuple[str | None, str | None]]
    notes: Notes

    def resolve_role(self, row: dict[str, Any], source_file: str) -> None:
        """Fill ``role_name`` and ``product_name`` from ``role_guid``; the GUID itself stays (10.9「役割の名前」)."""
        if row["role_guid"] not in self.roles:
            self.notes.add(W_ROLE_UNRESOLVED, "RoleGuid has no entry in ROLE_IDS of SystemIdentity.mdb", source_file)
        row["role_name"], row["product_name"] = self.roles.get(row["role_guid"], (None, None))


@dataclass(slots=True)
class _Input:
    """One row read from a table: where it came from, its declared values and the converted values of the other columns."""

    database: Database
    index: int
    values: dict[str, Any]
    undeclared: dict[str, object]


def _year_of(*filetimes: object) -> int | None:
    """The UTC year of the first FILETIME that is a time (10.9「日と年」)."""
    for filetime in filetimes:
        iso, _ = _instant(filetime)
        if iso is not None:
            return int(iso[:4])
    return None


def _place_days(values: dict[str, Any], year: int | None) -> tuple[list[tuple[str, int]], dict[str, int]]:
    """The non-zero ``Day`` cells as (00:00 UTC of that day, count), and the ones that fit no day as ``{"Day12": 3}``."""
    placed: list[tuple[str, int]] = []
    unplaced: dict[str, int] = {}
    for day in range(1, DAYS_PER_YEAR + 1):
        count = values.get(f"Day{day}")
        if not count:
            continue
        if year is None or day > (DAYS_PER_YEAR if calendar.isleap(year) else DAYS_PER_YEAR - 1):
            unplaced[f"Day{day}"] = int(count)
            continue
        moment = datetime(year, 1, 1, tzinfo=UTC) + timedelta(days=day - 1)
        placed.append((format_utc_iso(moment), int(count)))
    return placed, unplaced


def _client_record(item: _Input, env: _Env) -> dict[str, Any]:
    """One ``CLIENTS`` row as a parent row and its times: the days with their counts, ``InsertDate`` and ``LastAccess``."""
    database, values = item.database, item.values
    insert_date, _ = _instant(values.get("InsertDate"))
    last_access, _ = _instant(values.get("LastAccess"))
    year = _year_of(values.get("LastAccess"), values.get("InsertDate"))
    address, raw_address = _client_address(values.get("Address"))
    days, unplaced = _place_days(values, year)
    details: dict[str, object] = {}
    if raw_address is not None:
        details["raw_address"] = raw_address
    if unplaced:
        details["unplaced_days"] = unplaced
        env.notes.add(
            W_DAY_UNPLACED,
            "the row has no LastAccess or InsertDate, or the day is not in its year",
            database.source_file,
            len(unplaced),
        )
    if item.undeclared:
        details["undeclared_columns"] = item.undeclared
    row = {
        "source_file": database.source_file,
        "row_index": item.index,
        "year": year,
        "role_guid": guid_text(values["RoleGuid"]) if "RoleGuid" in values else "",
        "tenant_id": guid_text(values["TenantId"]) if "TenantId" in values else "",
        "total_accesses": values.get("TotalAccesses"),
        "address": address,
        "authenticated_user_name": values.get("AuthenticatedUserName"),
        "client_name": values.get("ClientName"),
        "details": details,
        "events": [
            *(("ACCESS", day, "day", count) for day, count in days),
            *(("ACCESS", moment, kind, None) for moment, kind in ((insert_date, "insert_date"), (last_access, "last_access")) if moment),
        ],
    }
    env.resolve_role(row, database.source_file)
    return row


def _plain_fields(table: str, values: dict[str, Any]) -> dict[str, object]:
    """The declared columns of a pattern-A table as columns: a time as text and ``_unix_ms``, the rest by type."""
    fields: dict[str, object] = {}
    for column, ese_type in _TABLE_COLUMNS[table].items():
        name = snake_case(column)
        value = values.get(column)
        if ese_type == "DateTime":
            fields[name], fields[f"{name}_unix_ms"] = _instant(value)
        elif value is None:
            fields[name] = None
        elif ese_type == "GUID":
            fields[name] = guid_text(value)
        elif ese_type in _INTEGER_TYPES:
            fields[name] = check_int64(table, column, int(value))
        else:
            fields[name] = str(value)
    return fields


def _plain_record(capability: str, item: _Input, env: _Env) -> dict[str, Any]:
    """A row of a table other than ``CLIENTS`` as columns; the times of a pattern-B capability are still among them."""
    table, values = _table_of(capability)[0], item.values
    row: dict[str, Any] = {"source_file": item.database.source_file, "row_index": item.index, **_plain_fields(table, values)}
    details: dict[str, object] = {}
    if capability == "ual_role_access":
        env.resolve_role(row, item.database.source_file)
    elif capability == "ual_dns":
        original = row["address"]
        row["address"] = unwrap_ipv4_mapped(original)
        if row["address"] != original:
            details["raw_address"] = original
    elif capability == "ual_system_identity":
        if "OSCurrentTimeZone" in values:
            row["os_current_time_zone"] = _signed_time_zone(int(values["OSCurrentTimeZone"]))
        if "OSLastBootUpTime" in values:
            details["raw_os_last_boot_up_time"] = values["OSLastBootUpTime"]
            row["os_last_boot_up_time"], row["os_last_boot_up_time_unix_ms"] = _boot_time(str(values["OSLastBootUpTime"]))
    if item.undeclared:
        details["undeclared_columns"] = item.undeclared
    row["details"] = details
    return row


def _row_times(capability: str, row: dict[str, Any]) -> list[tuple[str | None, str, str, None]]:
    """The non-empty times of a pattern-B row as ``(action, timestamp, time_kind, accesses)``."""
    return [(action, row[kind], kind, None) for _, kind, action in _PATTERN_B[capability][2] if row[kind] is not None]


def _json(details: dict[str, object]) -> str | None:
    return json.dumps(details, ensure_ascii=False, separators=(",", ":")) if details else None


def _read_scan(artifact_path: Path, notes: Notes, stack: ExitStack, context: RunContext) -> tuple[_Scan, list[Database]]:
    """Open the databases and note what is true of the ones ``capability`` reads."""
    capability = context.capability
    scan = _scan(artifact_path, notes, stack, context.output_dir)
    read = scan.year if _table_of(capability)[1] == "year" else scan.identity
    _note_read([*read, *(scan.identity if capability in _ROLE_CAPABILITIES else [])], notes)
    return scan, read


def _stamped(context: RunContext, source: str, rows: Iterator[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    return ({"_source": source, "_artifact_id": context.artifact_id, "_host_id": context.host_id, **row} for row in rows)


class UalRunner(BaseRunner):
    """Reads the ``.mdb`` files of ``ual_dir`` into the two pattern-A UAL capabilities."""

    supported_artifact_types = (ArtifactType.UAL_DIR,)
    merge_operation = "ual merge"
    runner_version = 5

    def _rows(self, context: RunContext, scan: _Scan, notes: Notes) -> Iterator[dict[str, Any]]:
        capability = context.capability
        table, kind = _PATTERN_A[capability]
        env = _Env({}, notes)
        for database in scan.year if kind == "year" else scan.identity:
            for index, (values, undeclared) in enumerate(_scan_table(database, table, notes)):
                row = _plain_record(capability, _Input(database, index, values, undeclared), env)
                row["details"] = _json(row["details"])
                yield {"action": None, **row}

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the databases are read in-process (see module docstring).
        del tool_path
        notes = Notes()
        with ExitStack() as stack:
            scan, _ = _read_scan(artifact_path, notes, stack, context)
            db_path = self._merge_and_export(context=context, incoming=_stamped(context, self.source_name, self._rows(context, scan, notes)))
        context.warnings.extend(notes.warnings(capability=context.capability, source=self.source_name))
        return db_path


class UalChildTableRunner(ChildTableRunner):
    """Reads the pattern-B UAL capabilities: a parent row per table row, a child row per time it holds (ADR-0073)."""

    supported_artifact_types = (ArtifactType.UAL_DIR,)
    merge_operation = "ual merge"
    runner_version = 5

    def _rows(self, context: RunContext, scan: _Scan, notes: Notes) -> Iterator[dict[str, Any]]:
        capability = context.capability
        table, kind = _table_of(capability)
        env = _Env(_roles(scan.identity, notes) if capability in _ROLE_CAPABILITIES else {}, notes)
        for database in scan.year if kind == "year" else scan.identity:
            for index, (values, undeclared) in enumerate(_scan_table(database, table, notes)):
                item = _Input(database, index, values, undeclared)
                if capability == "ual_client_access":
                    row = _client_record(item, env)
                else:
                    row = _plain_record(capability, item, env)
                    row["events"] = _row_times(capability, row)
                yield row

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the databases are read in-process (see module docstring).
        del tool_path
        if context.capability not in _PATTERN_B:
            msg = f"E_INPUT_UNSUPPORTED_TYPE: {context.capability} is not a UAL capability with two or more times in a row"
            raise ValueError(msg)
        notes = Notes()
        with ExitStack() as stack:
            scan, _ = _read_scan(artifact_path, notes, stack, context)
            db_path = self._merge_and_export(context=context, incoming=_stamped(context, self.source_name, self._rows(context, scan, notes)))
        context.warnings.extend(notes.warnings(capability=context.capability, source=self.source_name))
        return db_path


__all__ = ["UalChildTableRunner", "UalRunner"]
