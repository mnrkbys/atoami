# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a script run on Windows to make the fixtures, not a module of a package
"""Write the synthetic UAL databases of tests/test_ual_runner.py with the Windows ESE engine (esent.dll).

Run it on Windows (docs/design/14-quality-and-ops.md 14.17)::

    uv run --no-project --python 3.13 generate.py <output directory>
    uv run --no-project --python 3.13 generate.py <output directory> shared

The second form needs the first's output. It writes ``shared/`` (below); the first form writes the rest. Each form ends
by exiting the process without closing the databases, which is why they are two commands.

It writes ``year/Year.mdb`` (a year database), ``drift/Drift.mdb`` (a year database whose tables differ from
docs/design/10-normalized-schema.md 10.9), ``dirty/Year.mdb`` (the year database with a table added and left unclosed:
shutdown state 2), ``identity/SystemIdentity.mdb`` and ``identity_alt/SystemIdentity.mdb`` (two identity databases that
name one role differently), and ``shared/`` (``Year.mdb`` and ``SystemIdentity.mdb`` in one instance, left unclosed with
a series of logs that holds rows of both and a transaction that never committed).
Every value is made up here; nothing comes from a real host. The tables and columns are those of 10.9, with the
``DateTime`` columns holding FILETIMEs, as UAL's do.
"""

import ctypes
import os
import shutil
import struct
import sys
import uuid
from ctypes import Structure, byref, c_size_t, c_ulong, c_ushort, c_wchar_p
from datetime import UTC, datetime
from pathlib import Path

# ESE column types and flags (JET_coltyp*, JET_bitColumn*).
BIT, UBYTE, SHORT, LONG, CURRENCY, SINGLE, DOUBLE, DATETIME, BINARY, TEXT, LONGBINARY, LONGTEXT, ULONG, LONGLONG, GUID, USHORT = (
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17,
)  # fmt: skip
FIXED, TAGGED, AUTOINC = 0x1, 0x2, 0x10
WESTERN, UNICODE = 1252, 1200


class COLUMNDEF(Structure):
    _fields_ = [
        ("cbStruct", c_ulong),
        ("columnid", c_ulong),
        ("coltyp", c_ulong),
        ("wCountry", c_ushort),
        ("langid", c_ushort),
        ("cp", c_ushort),
        ("wCollate", c_ushort),
        ("cbMax", c_ulong),
        ("grbit", c_ulong),
    ]


Columns = list[tuple[str, int, int, int]]


class Engine:
    """One ESE instance with one session and one attached database, and the few calls the fixtures need."""

    def __init__(self, directory: Path, name: str, *, create: bool) -> None:
        self.directory = directory
        self.name = name
        self.ese = ctypes.WinDLL("esent.dll")
        self.instance = c_size_t(0)
        self.session = c_size_t(0)
        self.database = c_ulong(0)
        self.check("SetPageSize", self.ese.JetSetSystemParameterW(None, c_size_t(0), c_ulong(64), c_size_t(4096), None))
        self.check("CreateInstance", self.ese.JetCreateInstanceW(byref(self.instance), c_wchar_p(f"ualgen-{os.getpid()}")))
        for parameter, path in ((0, f"{directory}\\"), (1, f"{directory}\\tmp\\"), (2, f"{directory}\\")):
            self.check(
                "SetPath", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(parameter), c_size_t(0), c_wchar_p(path))
            )
        self.check("BaseName", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(3), c_size_t(0), c_wchar_p("Svc")))
        self.check("LogFileSize", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(11), c_size_t(64), None))
        self.check("Init", self.ese.JetInit(byref(self.instance)))
        self.check("BeginSession", self.ese.JetBeginSessionW(self.instance, byref(self.session), None, None))
        path = c_wchar_p(f"{directory}\\{name}")
        if create:
            self.check("CreateDatabase", self.ese.JetCreateDatabaseW(self.session, path, None, byref(self.database), 0))
        else:
            self.check("AttachDatabase", self.ese.JetAttachDatabaseW(self.session, path, c_ulong(0)))
            self.check("OpenDatabase", self.ese.JetOpenDatabaseW(self.session, path, None, byref(self.database), c_ulong(0)))

    def check(self, name: str, rc: int) -> None:
        if rc < 0:
            msg = f"{name} failed: {rc}"
            raise SystemExit(msg)

    def begin(self) -> None:
        self.check("Begin", self.ese.JetBeginTransaction(self.session))

    def commit(self) -> None:
        self.check("Commit", self.ese.JetCommitTransaction(self.session, 0))

    def attach(self, name: str) -> None:
        """Attach a second database to the instance; the calls that follow work on it."""
        path = c_wchar_p(f"{self.directory}\\{name}")
        self.check("AttachDatabase", self.ese.JetAttachDatabaseW(self.session, path, c_ulong(0)))
        self.check("OpenDatabase", self.ese.JetOpenDatabaseW(self.session, path, None, byref(self.database), c_ulong(0)))

    def open_table(self, name: str, columns: list[str]) -> tuple[c_size_t, dict[str, int]]:
        table = c_size_t(0)
        self.check("OpenTable", self.ese.JetOpenTableW(self.session, self.database, c_wchar_p(name), None, c_ulong(0), c_ulong(0), byref(table)))
        ids: dict[str, int] = {}
        for column in columns:
            definition = COLUMNDEF()
            definition.cbStruct = ctypes.sizeof(COLUMNDEF)
            self.check(
                "ColumnInfo " + column,
                self.ese.JetGetTableColumnInfoW(
                    self.session, table, c_wchar_p(column), byref(definition), c_ulong(ctypes.sizeof(COLUMNDEF)), c_ulong(0)
                ),
            )
            ids[column] = definition.columnid
        return table, ids

    def create_table(self, name: str, columns: Columns, *, autoincrement: bool = True) -> tuple[c_size_t, dict[str, int]]:
        table = c_size_t(0)
        self.begin()
        self.check("CreateTable", self.ese.JetCreateTableW(self.session, self.database, c_wchar_p(name), c_ulong(0), c_ulong(100), byref(table)))
        ids: dict[str, int] = {}
        # No index: the rows are read in the order they were inserted, which is all the tests need.
        every = [("AutoIncId", LONG, FIXED | AUTOINC, 0), *columns] if autoincrement else columns
        for column, coltyp, grbit, codepage in every:
            definition = COLUMNDEF(ctypes.sizeof(COLUMNDEF), 0, coltyp, 0, 0, codepage, 0, 0, grbit)
            column_id = c_ulong(0)
            self.check(
                "AddColumn " + column,
                self.ese.JetAddColumnW(self.session, table, c_wchar_p(column), byref(definition), None, c_ulong(0), byref(column_id)),
            )
            ids[column] = column_id.value
        self.commit()
        return table, ids

    def insert(self, table: c_size_t, ids: dict[str, int], values: dict[str, bytes]) -> None:
        self.check("PrepareUpdate", self.ese.JetPrepareUpdate(self.session, table, c_ulong(0)))
        for column, data in values.items():
            self.check(
                "SetColumn " + column,
                self.ese.JetSetColumn(self.session, table, c_ulong(ids[column]), ctypes.c_char_p(data), c_ulong(len(data)), c_ulong(0), None),
            )
        self.check("Update", self.ese.JetUpdate(self.session, table, None, c_ulong(0), None))

    def fill(self, name: str, columns: Columns, rows: list[dict[str, bytes]], *, autoincrement: bool = True) -> None:
        table, ids = self.create_table(name, columns, autoincrement=autoincrement)
        self.begin()
        for row in rows:
            self.insert(table, ids, row)
        self.commit()
        self.check("CloseTable", self.ese.JetCloseTable(self.session, table))

    def close(self) -> None:
        self.check("CloseDatabase", self.ese.JetCloseDatabase(self.session, self.database, c_ulong(0)))
        self.check("DetachDatabase", self.ese.JetDetachDatabaseW(self.session, c_wchar_p(f"{self.directory}\\{self.name}")))
        self.check("EndSession", self.ese.JetEndSession(self.session, c_ulong(0)))
        self.check("Term", self.ese.JetTerm(self.instance))


def filetime(moment: datetime) -> bytes:
    return struct.pack("<q", int((moment - datetime(1601, 1, 1, tzinfo=UTC)).total_seconds()) * 10_000_000)


def utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def int_bytes(value: int, size: int, *, signed: bool = False) -> bytes:
    return value.to_bytes(size, "little", signed=signed)


def guid(text: str) -> bytes:
    return uuid.UUID(text).bytes_le


def at(*parts: int) -> bytes:
    return filetime(datetime(*parts, tzinfo=UTC))


FILE_SERVER = "10a9226f-50ee-49d8-a393-9a501d47ce04"
DNS_SERVER = "6c4d0d4a-2f3b-4a2c-8f1e-0a8f0d2f0a01"
UNKNOWN_ROLE = "99999999-0000-0000-0000-000000000001"
NO_TENANT = "00000000-0000-0000-0000-000000000000"
VM_GUID = "11111111-1111-1111-1111-111111111111"
BIOS_GUID = "22222222-2222-2222-2222-222222222222"

DAYS = [f"Day{day}" for day in range(1, 367)]
CLIENT_COLUMNS: Columns = [
    ("RoleGuid", GUID, FIXED, 0),
    ("TenantId", GUID, FIXED, 0),
    ("TotalAccesses", ULONG, FIXED, 0),
    ("InsertDate", DATETIME, FIXED, 0),
    ("LastAccess", DATETIME, FIXED, 0),
    ("Address", BINARY, 0, 0),
    ("AuthenticatedUserName", LONGTEXT, TAGGED, UNICODE),
    ("ClientName", LONGTEXT, TAGGED, UNICODE),
    *((day, USHORT, TAGGED, 0) for day in DAYS),  # tagged: ESE allows only 127 fixed columns, and a Day that was never set is null
]


def client(  # noqa: PLR0913 -- one parameter per CLIENTS column the case sets
    role: str,
    *,
    total: int,
    inserted: bytes | None,
    last: bytes | None,
    address: bytes | None,
    user: str | None,
    client_name: str | None,
    days: dict[int, int],
) -> dict[str, bytes]:
    row: dict[str, bytes] = {"RoleGuid": guid(role), "TenantId": guid(NO_TENANT), "TotalAccesses": int_bytes(total, 4)}
    row.update({column: value for column, value in (("InsertDate", inserted), ("LastAccess", last), ("Address", address)) if value is not None})
    if user is not None:
        row["AuthenticatedUserName"] = utf16(user)
    if client_name is not None:
        row["ClientName"] = utf16(client_name)
    row.update({f"Day{day}": int_bytes(count, 2) for day, count in days.items()})
    return row


def build_year(directory: Path, name: str) -> None:
    """A year database: CLIENTS rows for each case of 10.9「日と年」「アドレス」, then the other three tables."""
    directory.mkdir(parents=True)
    engine = Engine(directory, name, create=True)
    engine.fill(
        "CLIENTS",
        CLIENT_COLUMNS,
        [
            # 2026 is not a leap year: Mar 1 is Day60, Mar 5 is Day64. 4-byte address.
            client(
                FILE_SERVER,
                total=5,
                inserted=at(2026, 3, 1, 10),
                last=at(2026, 3, 5, 12),
                address=bytes([10, 0, 0, 10]),
                user="CONTOSO\\alice",
                client_name="client1",
                days={60: 2, 64: 3},
            ),
            # 2028 is a leap year: Dec 30 is Day365 and Dec 31 is Day366. 16-byte address ::1; a role ROLE_IDS lacks.
            client(
                UNKNOWN_ROLE,
                total=5,
                inserted=at(2028, 12, 30),
                last=at(2028, 12, 31, 23, 59, 59),
                address=bytes(15) + b"\x01",
                user="CONTOSO\\bob",
                client_name=None,
                days={365: 1, 366: 4},
            ),
            # 2027 is not a leap year: Day366 fits no day. An IPv4-mapped IPv6 address (::ffff:10.1.1.1).
            client(
                FILE_SERVER,
                total=9,
                inserted=at(2027, 12, 31),
                last=at(2027, 12, 31, 1),
                address=bytes(10) + b"\xff\xff" + bytes([10, 1, 1, 1]),
                user=None,
                client_name="client3",
                days={365: 2, 366: 7},
            ),
            # No LastAccess: the year comes from InsertDate (Jul 1 2026 is Day182). A 5-byte address.
            client(
                FILE_SERVER,
                total=1,
                inserted=at(2026, 7, 1),
                last=None,
                address=bytes([1, 2, 3, 4, 5]),
                user="CONTOSO\\carol",
                client_name=None,
                days={182: 1},
            ),
            # Neither time: no year, so no day can be placed. No address at all.
            client(FILE_SERVER, total=4, inserted=None, last=None, address=None, user=None, client_name=None, days={12: 3, 100: 1}),
            # Every Day cell is 0: a parent row without children. A global IPv6 address.
            client(
                FILE_SERVER,
                total=0,
                inserted=at(2026, 2, 2),
                last=at(2026, 2, 2),
                address=bytes.fromhex("20010db8000000000000000000000001"),
                user="CONTOSO\\dave",
                client_name="client6",
                days={},
            ),
        ],
        autoincrement=False,
    )
    engine.fill(
        "ROLE_ACCESS",
        [("RoleGuid", GUID, FIXED, 0), ("FirstSeen", DATETIME, FIXED, 0), ("LastSeen", DATETIME, FIXED, 0)],
        [
            {"RoleGuid": guid(FILE_SERVER), "FirstSeen": at(2026, 1, 1), "LastSeen": at(2027, 1, 1, 0, 30)},
            {"RoleGuid": guid(UNKNOWN_ROLE), "FirstSeen": at(2026, 5, 5), "LastSeen": at(2026, 6, 6)},
            # Only FirstSeen is set; then neither is (ADR-0073).
            {"RoleGuid": guid(FILE_SERVER), "FirstSeen": at(2026, 9, 9)},
            {"RoleGuid": guid(FILE_SERVER)},
        ],
        autoincrement=False,
    )
    engine.fill(
        "DNS",
        [("LastSeen", DATETIME, FIXED, 0), ("Address", LONGTEXT, TAGGED, UNICODE), ("HostName", LONGTEXT, TAGGED, UNICODE)],
        [
            {"LastSeen": at(2026, 4, 1), "Address": utf16("10.0.0.2"), "HostName": utf16("dc1.example.test")},
            {"LastSeen": at(2026, 4, 2), "Address": utf16("::ffff:10.1.1.1"), "HostName": utf16("mapped.example.test")},
            {"LastSeen": at(2026, 4, 3), "Address": utf16("::1"), "HostName": utf16("localhost")},
            {"LastSeen": at(2026, 4, 4), "Address": utf16("not-an-address"), "HostName": utf16("odd.example.test")},
        ],
        autoincrement=False,
    )
    engine.fill(
        "VIRTUALMACHINES",
        [
            ("VmGuid", GUID, FIXED, 0),
            ("BIOSGuid", GUID, FIXED, 0),
            ("CreationTime", DATETIME, FIXED, 0),
            ("LastSeenActive", DATETIME, FIXED, 0),
            ("SerialNumber", LONGTEXT, TAGGED, UNICODE),
        ],
        [
            {
                "VmGuid": guid(VM_GUID),
                "BIOSGuid": guid(BIOS_GUID),
                "CreationTime": at(2026, 8, 1),
                "LastSeenActive": at(2026, 9, 1),
                "SerialNumber": utf16("1234-5678"),
            },
            # Only LastSeenActive is set; then neither time is.
            {"VmGuid": guid(VM_GUID), "LastSeenActive": at(2026, 9, 2)},
            {"VmGuid": guid(VM_GUID), "SerialNumber": utf16("no-times")},
        ],
        autoincrement=False,
    )
    engine.close()


def build_drift(directory: Path, name: str) -> None:
    """A year database whose tables differ from 10.9: an extra column, a missing column, a changed type, an extra table."""
    directory.mkdir(parents=True)
    engine = Engine(directory, name, create=True)
    engine.fill(
        "CLIENTS",
        [
            ("RoleGuid", GUID, FIXED, 0),
            ("TenantId", GUID, FIXED, 0),
            # TotalAccesses is a Long here, where 10.9 says UnsignedLong; InsertDate is present, LastAccess is not (a missing column).
            ("TotalAccesses", LONG, FIXED, 0),
            ("InsertDate", DATETIME, FIXED, 0),
            ("Address", BINARY, 0, 0),
            ("AuthenticatedUserName", LONGTEXT, TAGGED, UNICODE),
            # ClientName is missing; ExtraText is not in 10.9.
            ("ExtraText", LONGTEXT, TAGGED, UNICODE),
            ("Day60", USHORT, FIXED, 0),
        ],
        [
            {
                "RoleGuid": guid(FILE_SERVER),
                "TenantId": guid(NO_TENANT),
                "TotalAccesses": int_bytes(2, 4, signed=True),
                "InsertDate": at(2026, 3, 1),
                "Address": bytes([10, 0, 0, 1]),
                "AuthenticatedUserName": utf16("CONTOSO\\erin"),
                "ExtraText": utf16("extra"),
                "Day60": int_bytes(2, 2),
            },
        ],
        autoincrement=False,
    )
    # DNS lacks HostName.
    engine.fill(
        "DNS",
        [("LastSeen", DATETIME, FIXED, 0), ("Address", LONGTEXT, TAGGED, UNICODE)],
        [{"LastSeen": at(2026, 4, 1), "Address": utf16("10.0.0.2")}],
        autoincrement=False,
    )
    engine.fill("MORE_THINGS", [("Value", LONG, FIXED, 0)], [{"Value": int_bytes(1, 4, signed=True)}], autoincrement=False)
    engine.close()


SYSTEM_IDENTITY_COLUMNS: Columns = [
    ("CreationTime", DATETIME, FIXED, 0),
    ("PhysicalProcessorCount", UBYTE, FIXED, 0),
    ("CoresPerPhysicalProcessor", UBYTE, FIXED, 0),
    ("LogicalProcessorsPerPhysicalProcessor", UBYTE, FIXED, 0),
    ("MaximumMemory", LONGLONG, FIXED, 0),
    ("OSMajor", UBYTE, FIXED, 0),
    ("OSMinor", UBYTE, FIXED, 0),
    ("OSBuildNumber", USHORT, FIXED, 0),
    ("OSPlatformId", USHORT, FIXED, 0),
    ("ServicePackMajor", UBYTE, FIXED, 0),
    ("ServicePackMinor", UBYTE, FIXED, 0),
    ("OSSuiteMask", USHORT, FIXED, 0),
    ("OSProductType", UBYTE, FIXED, 0),
    ("OSCurrentTimeZone", USHORT, FIXED, 0),
    ("OSDaylightInEffect", BIT, FIXED, 0),
    ("SystemManufacturer", LONGTEXT, TAGGED, UNICODE),
    ("SystemProductName", LONGTEXT, TAGGED, UNICODE),
    ("SystemSMBIOSUUID", LONGTEXT, TAGGED, UNICODE),
    ("SystemSerialNumber", LONGTEXT, TAGGED, UNICODE),
    ("SystemDNSHostName", LONGTEXT, TAGGED, UNICODE),
    ("SystemDomainName", LONGTEXT, TAGGED, UNICODE),
    ("OSSerialNumber", LONGTEXT, TAGGED, UNICODE),
    ("OSCountryCode", LONGTEXT, TAGGED, UNICODE),
    ("OSLastBootUpTime", LONGTEXT, TAGGED, UNICODE),
]


def identity_row(created: bytes | None, zone: int, boot: str, host: str) -> dict[str, bytes]:
    row = {
        "PhysicalProcessorCount": int_bytes(2, 1),
        "CoresPerPhysicalProcessor": int_bytes(4, 1),
        "LogicalProcessorsPerPhysicalProcessor": int_bytes(8, 1),
        "MaximumMemory": int_bytes(17179869184, 8, signed=True),
        "OSMajor": int_bytes(10, 1),
        "OSMinor": int_bytes(0, 1),
        "OSBuildNumber": int_bytes(26100, 2),
        "OSPlatformId": int_bytes(2, 2),
        "ServicePackMajor": int_bytes(0, 1),
        "ServicePackMinor": int_bytes(0, 1),
        "OSSuiteMask": int_bytes(400, 2),
        "OSProductType": int_bytes(3, 1),
        "OSCurrentTimeZone": int_bytes(zone, 2),
        "OSDaylightInEffect": b"\x01",
        "SystemManufacturer": utf16("Example Corp"),
        "SystemProductName": utf16("Example Server"),
        "SystemSMBIOSUUID": utf16("33333333-3333-3333-3333-333333333333"),
        "SystemSerialNumber": utf16("SN-0001"),
        "SystemDNSHostName": utf16(host),
        "SystemDomainName": utf16("example.test"),
        "OSSerialNumber": utf16("00000-00000-00000-AAAAA"),
        "OSCountryCode": utf16("1"),
        "OSLastBootUpTime": utf16(boot),
    }
    if created is not None:
        row["CreationTime"] = created
    return row


def build_identity(directory: Path, name: str, *, alt: bool) -> None:
    """``SystemIdentity.mdb``. ``alt`` names the File Server role differently, to show that the first database in order wins."""
    directory.mkdir(parents=True)
    engine = Engine(directory, name, create=True)
    engine.fill(
        "SYSTEM_IDENTITY",
        SYSTEM_IDENTITY_COLUMNS,
        [
            # +540 minutes (UTC+9) as the WMI date-time says it too; OSDaylightInEffect is 1.
            identity_row(at(2026, 10, 17, 16, 29, 18), 540, "20261018012656.499641+540", "SERVER1"),
            # 65116 is -420 stored unsigned; the boot time's offset is -420, so UTC is seven hours later. No CreationTime.
            identity_row(None, 65116, "20210605044708.644043-420", "SERVER2"),
            # Zone 0 and an offset of 0.
            identity_row(at(2025, 1, 1), 0, "20250101000000.000000+000", "SERVER3"),
            # 32768 is the first negative value; a boot time that is not a WMI date-time.
            identity_row(at(2024, 1, 1), 32768, "not a time", "SERVER4"),
            # No CreationTime and a boot time that is not a WMI date-time: the row holds no time at all.
            identity_row(None, 0, "not a time", "SERVER5"),
        ],
        autoincrement=False,
    )
    engine.fill(
        "CHAINED_DATABASES",
        [("Year", USHORT, FIXED, 0), ("FileName", TEXT, 0, WESTERN)],
        [
            {"Year": int_bytes(2026, 2), "FileName": b"{AAAAAAAA-0000-0000-0000-000000002026}.mdb"},
            {"Year": int_bytes(2027, 2), "FileName": b"{AAAAAAAA-0000-0000-0000-000000002027}.mdb"},
        ],
        autoincrement=False,
    )
    engine.fill(
        "ROLE_IDS",
        [("RoleGuid", GUID, FIXED, 0), ("ProductName", LONGTEXT, TAGGED, UNICODE), ("RoleName", LONGTEXT, TAGGED, UNICODE)],
        [
            {"RoleGuid": guid(FILE_SERVER), "ProductName": utf16("Windows Server"), "RoleName": utf16("Alt File Server" if alt else "File Server")},
            {"RoleGuid": guid(DNS_SERVER), "ProductName": utf16("Windows Server"), "RoleName": utf16("DNS Server")},
        ],
        autoincrement=False,
    )
    engine.close()


def leave_dirty(directory: Path, name: str) -> None:
    """Attach the clean year database again, add a table and exit without closing: the header keeps the dirty-shutdown state."""
    engine = Engine(directory, name, create=False)
    table, ids = engine.create_table("ONLY_IN_THE_LOG", [("Value", LONG, FIXED, 0)], autoincrement=False)
    engine.begin()
    engine.insert(table, ids, {"Value": int_bytes(1, 4, signed=True)})
    engine.commit()
    print("exiting without JetTerm", directory, flush=True)
    os._exit(0)  # noqa: SLF001 -- the point is to leave the database unclosed


NEW_ROLE = "5a5a5a5a-0000-0000-0000-000000000042"


def leave_dirty_together(directory: Path, year_name: str, identity_name: str) -> None:
    """Both databases in one instance, so one series of logs holds both: add rows to each, leave a transaction open, and exit.

    The year database gets a DNS row and a ROLE_ACCESS row for a role only the logs name, and a DNS row of a transaction
    that never commits; the identity database gets that role in ROLE_IDS.
    """
    engine = Engine(directory, year_name, create=False)
    year = c_ulong(engine.database.value)
    engine.attach(identity_name)
    identity = c_ulong(engine.database.value)
    engine.database = identity
    roles, role_ids = engine.open_table("ROLE_IDS", ["RoleGuid", "ProductName", "RoleName"])
    engine.begin()
    engine.insert(roles, role_ids, {"RoleGuid": guid(NEW_ROLE), "ProductName": utf16("Logged Product"), "RoleName": utf16("Logged Role")})
    engine.commit()
    engine.database = year
    access, access_ids = engine.open_table("ROLE_ACCESS", ["RoleGuid", "FirstSeen", "LastSeen"])
    engine.begin()
    engine.insert(access, access_ids, {"RoleGuid": guid(NEW_ROLE), "FirstSeen": at(2026, 10, 1), "LastSeen": at(2026, 10, 2)})
    engine.commit()
    dns, dns_ids = engine.open_table("DNS", ["LastSeen", "Address", "HostName"])
    engine.begin()
    engine.insert(dns, dns_ids, {"LastSeen": at(2026, 4, 5), "Address": utf16("10.0.0.3"), "HostName": utf16("logged.example.test")})
    engine.commit()
    engine.begin()
    engine.insert(dns, dns_ids, {"LastSeen": at(2026, 4, 6), "Address": utf16("10.0.0.4"), "HostName": utf16("open.example.test")})
    print("exiting without JetTerm", directory, flush=True)
    os._exit(0)  # noqa: SLF001 -- the point is to leave the databases unclosed


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    if sys.argv[2:] == ["shared"]:
        # Run after the first form: both databases go into one directory and one instance, so they share their logs.
        shutil.rmtree(out / "shared", ignore_errors=True)
        (out / "shared").mkdir()
        shutil.copyfile(out / "year" / "Year.mdb", out / "shared" / "Year.mdb")
        shutil.copyfile(out / "identity" / "SystemIdentity.mdb", out / "shared" / "SystemIdentity.mdb")
        leave_dirty_together(out / "shared", "Year.mdb", "SystemIdentity.mdb")
    shutil.rmtree(out, ignore_errors=True)
    # One directory per database: each has its own transaction logs, which must not meet another database's.
    build_year(out / "year", "Year.mdb")
    build_identity(out / "identity", "SystemIdentity.mdb", alt=False)
    build_identity(out / "identity_alt", "SystemIdentity.mdb", alt=True)
    build_drift(out / "drift", "Drift.mdb")
    shutil.copytree(out / "year", out / "dirty")
    leave_dirty(out / "dirty", "Year.mdb")


if __name__ == "__main__":
    main()
