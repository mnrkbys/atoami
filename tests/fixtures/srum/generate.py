# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a script run on Windows to make the fixtures, not a module of a package
"""Write the synthetic SRUDB.dat fixtures of tests/test_srum_runner.py with the Windows ESE engine (esent.dll).

Run it on Windows (docs/design/14-quality-and-ops.md 14.16)::

    uv run --no-project --python 3.13 generate.py <output directory>

It writes ``clean/SRUDB.dat`` (closed with JetTerm: shutdown state 3) and ``dirty/SRUDB.dat`` (the same
content, then a table added and an exit without JetTerm: shutdown state 2, as a database copied while SRUM is
writing. The added table is only in the transaction logs, so a reader that does not apply them does not see it).
Every value is made up here; nothing comes from a real host. The tables and columns follow the table catalog
of ``atoami/runners/srum/catalog.yaml`` except where a case below is meant to differ from it, and
each such difference is named in a comment.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import struct
import sys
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


def ole_date(moment: datetime) -> bytes:
    days = (moment - datetime(1899, 12, 30, tzinfo=UTC)).total_seconds() / 86400
    return struct.pack("<d", days)


def filetime(moment: datetime) -> bytes:
    return struct.pack("<q", int((moment - datetime(1601, 1, 1, tzinfo=UTC)).total_seconds()) * 10_000_000)


def utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def int_bytes(value: int, size: int, *, signed: bool = True) -> bytes:
    return value.to_bytes(size, "little", signed=signed)


def sid(text: str) -> bytes:
    revision, authority, *subauthorities = (int(part) for part in text.split("-")[1:])
    return bytes([revision, len(subauthorities)]) + authority.to_bytes(6, "big") + b"".join(int_bytes(sub, 4, signed=False) for sub in subauthorities)


T1 = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)
T2 = datetime(2026, 10, 2, 8, 30, 15, tzinfo=UTC)
T3 = datetime(2026, 10, 3, 23, 59, 59, tzinfo=UTC)

ID_MAP = [
    # (IdType, IdIndex, IdBlob); None leaves the blob null.
    (0, 1, None),  # an application with no blob
    (3, 2, None),  # a SID with no blob
    (0, 3, utf16("C:\\Tools\\demo.exe") + b"\x00\x00"),
    (0, 4, utf16("!!csrss.exe!2025/11/01:19:32:58!b226!") + b"\x00\x00"),
    (1, 5, utf16("Dnscache") + b"\x00\x00"),
    (2, 6, utf16("Contoso.Demo_1.0.0.0_x64__abc123") + b"\x00\x00"),
    (3, 7, sid("S-1-5-18")),
    (3, 8, sid("S-1-5-21-111-222-333-1001")),
    (9, 9, b"\x01\x02\x03\x04"),  # a type no one knows
    (3, 10, b"\x01\x02\x03"),  # a SID that is too short to be one
    (0, 11, utf16("C:\\Never\\referenced.exe") + b"\x00\x00"),  # no row refers to it
]

# (name, type, flags, code page); the autoincrement AutoIncId column and its index are added to every table.
Columns = list[tuple[str, int, int, int]]


def common() -> Columns:
    return [("TimeStamp", DATETIME, FIXED, 0), ("AppId", LONG, FIXED, 0), ("UserId", LONG, FIXED, 0)]


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    build(out / "clean")
    shutil.rmtree(out / "dirty", ignore_errors=True)
    shutil.copytree(out / "clean", out / "dirty")
    leave_dirty(out / "dirty")


class Engine:
    """One ESE instance with one session and one attached database, and the few calls the fixtures need."""

    def __init__(self, directory: Path, *, create: bool) -> None:
        self.directory = directory
        self.ese = ctypes.WinDLL("esent.dll")
        self.instance = c_size_t(0)
        self.session = c_size_t(0)
        self.database = c_ulong(0)
        self.check("SetPageSize", self.ese.JetSetSystemParameterW(None, c_size_t(0), c_ulong(64), c_size_t(4096), None))
        self.check("CreateInstance", self.ese.JetCreateInstanceW(byref(self.instance), c_wchar_p(f"srumgen-{os.getpid()}")))
        for parameter, path in ((0, f"{directory}\\"), (1, f"{directory}\\tmp\\"), (2, f"{directory}\\")):
            self.check(
                "SetPath", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(parameter), c_size_t(0), c_wchar_p(path))
            )
        self.check("BaseName", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(3), c_size_t(0), c_wchar_p("SRU")))
        self.check("LogFileSize", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(11), c_size_t(64), None))
        self.check("Init", self.ese.JetInit(byref(self.instance)))
        self.check("BeginSession", self.ese.JetBeginSessionW(self.instance, byref(self.session), None, None))
        path = c_wchar_p(f"{directory}\\SRUDB.dat")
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
        self.check("DetachDatabase", self.ese.JetDetachDatabaseW(self.session, c_wchar_p(f"{self.directory}\\SRUDB.dat")))
        self.check("EndSession", self.ese.JetEndSession(self.session, c_ulong(0)))
        self.check("Term", self.ese.JetTerm(self.instance))


def stamp(moment: datetime, app: int, user: int) -> dict[str, bytes]:
    return {"TimeStamp": ole_date(moment), "AppId": int_bytes(app, 4), "UserId": int_bytes(user, 4)}


def build(directory: Path) -> None:
    """The clean database: every table below, then a detach and JetTerm."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    engine = Engine(directory, create=True)

    # SruDbIdMapTable: IdType UnsignedByte, IdIndex Long, IdBlob LongBinary.
    engine.fill(
        "SruDbIdMapTable",
        [("IdType", UBYTE, FIXED, 0), ("IdIndex", LONG, FIXED, 0), ("IdBlob", LONGBINARY, TAGGED, 0)],
        [
            {"IdType": int_bytes(kind, 1, signed=False), "IdIndex": int_bytes(index, 4)} | ({} if blob is None else {"IdBlob": blob})
            for kind, index, blob in ID_MAP
        ],
        autoincrement=False,
    )
    # SRUM's own bookkeeping, which is never stored.
    engine.fill(
        "SruDbCheckpointTable",
        [("ProviderId", GUID, FIXED, 0), ("CheckpointId", LONG, FIXED, 0)],
        [{"ProviderId": bytes(16), "CheckpointId": int_bytes(1, 4)}],
        autoincrement=False,
    )

    # Windows Network Data Usage Monitor, as a Windows 10 host writes it: no WakeCount column (the catalog has one).
    engine.fill(
        "{973F5D5C-1D90-4944-BE8E-24B94231A174}",
        [
            *common(),
            ("InterfaceLuid", LONGLONG, FIXED, 0),
            ("L2ProfileId", LONG, FIXED, 0),
            ("L2ProfileFlags", LONG, FIXED, 0),
            ("BytesSent", LONGLONG, FIXED, 0),
            ("BytesRecvd", LONGLONG, FIXED, 0),
        ],
        [
            stamp(T1, 3, 7)
            | {
                "InterfaceLuid": int_bytes(1689399632855040, 8),
                "L2ProfileId": int_bytes(0, 4),
                "BytesSent": int_bytes(1000, 8),
                "BytesRecvd": int_bytes(2000, 8),
            },
            stamp(T2, 4, 8)
            | {
                "InterfaceLuid": int_bytes(1689399632855040, 8),
                "L2ProfileId": int_bytes(5, 4),
                "L2ProfileFlags": int_bytes(1, 4),
                "BytesSent": int_bytes(2**62, 8),
                "BytesRecvd": int_bytes(-(2**62), 8),
            },
            # AppId 999 and UserId 998 are not in SruDbIdMapTable.
            stamp(T3, 999, 998) | {"BytesSent": int_bytes(1, 8)},
            # A row with a TimeStamp and an AppId only, whose IdType no one knows.
            {"TimeStamp": ole_date(T3), "AppId": int_bytes(9, 4)},
            # Entries without a usable blob: an application with none, a SID with none.
            stamp(T3, 1, 2),
            # A SID that is too short, and a UserId that names a service, not a SID.
            stamp(T3, 3, 10),
            stamp(T3, 3, 5),
        ],
    )

    # App Timeline Provider: EndTime is a FILETIME (0 in the second row).
    engine.fill(
        "{5C8CF1C7-7257-4F13-B223-970EF5939312}",
        [*common(), ("Flags", LONG, FIXED, 0), ("EndTime", LONGLONG, FIXED, 0), ("DurationMS", LONG, FIXED, 0)],
        [
            stamp(T1, 5, 7) | {"Flags": int_bytes(17563648, 4), "EndTime": filetime(T2), "DurationMS": int_bytes(609494, 4)},
            stamp(T2, 6, 7) | {"Flags": int_bytes(0, 4), "EndTime": int_bytes(0, 8), "DurationMS": int_bytes(2**31 - 1, 4)},
        ],
    )

    # vfuprov: Flags is UnsignedLong here, where the catalog says Long (a column whose type differs from the catalog).
    # The rows hold three times, two (StartTime 0) and none (ADR-0073).
    engine.fill(
        "{7ACBBAA3-D029-4BE4-9A7A-0885927F1D8F}",
        [*common(), ("Flags", ULONG, FIXED, 0), ("StartTime", LONGLONG, FIXED, 0), ("EndTime", LONGLONG, FIXED, 0), ("Usage", BINARY, 0, 0)],
        [
            stamp(T1, 3, 7)
            | {
                "Flags": int_bytes(4294967295, 4, signed=False),
                "StartTime": filetime(T1),
                "EndTime": filetime(T2),
                "Usage": bytes.fromhex("a19f5e0005000000"),
            },
            # StartTime is 0 (no time), EndTime and TimeStamp are set.
            stamp(T2, 4, 7) | {"Flags": int_bytes(1, 4, signed=False), "StartTime": int_bytes(0, 8), "EndTime": filetime(T3)},
            # No TimeStamp, and both FILETIMEs are 0: the row holds no time at all.
            {"AppId": int_bytes(5, 4), "Flags": int_bytes(2, 4, signed=False), "StartTime": int_bytes(0, 8), "EndTime": int_bytes(0, 8)},
        ],
    )

    # Application Resource Usage Provider: columns the catalog does not have (ExtraCounter, ExtraText).
    engine.fill(
        "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}",
        [*common(), ("ForegroundCycleTime", LONGLONG, FIXED, 0), ("ExtraCounter", LONG, FIXED, 0), ("ExtraText", LONGTEXT, TAGGED, UNICODE)],
        [
            stamp(T1, 3, 7) | {"ForegroundCycleTime": int_bytes(123456789012, 8), "ExtraCounter": int_bytes(42, 4), "ExtraText": utf16("extra")},
            stamp(T2, 4, 7) | {"ForegroundCycleTime": int_bytes(0, 8)},
        ],
    )

    # Tagged Energy Provider: Tag is Text in code page 1252 whose values are UTF-16LE, as on a Windows 11 host.
    # The third value has an odd number of bytes and is not UTF-16LE.
    engine.fill(
        "{B6D82AF1-F780-4E17-8077-6CB9AD8A6FC4}",
        [*common(), ("Metadata", LONGLONG, FIXED, 0), ("Energy Data", BINARY, 0, 0), ("Tag", TEXT, 0, WESTERN)],
        [
            stamp(T1, 3, 7)
            | {"Metadata": int_bytes(22320945037313, 8), "Energy Data": bytes(4), "Tag": utf16("{00000000-0000-0000-0000-000000000000}:nv")},
            stamp(T2, 3, 7) | {"Metadata": int_bytes(1, 8), "Energy Data": b"\x01\x02", "Tag": utf16("tag") + b"\x00\x00"},
            stamp(T3, 3, 7) | {"Metadata": int_bytes(2, 8), "Tag": b"abc"},
        ],
    )

    # A table the catalog does not know, with a column of every type the conversion rules name.
    engine.fill(
        "{11111111-2222-3333-4444-555555555555}",
        [
            *common(),
            ("TypeBit", BIT, FIXED, 0),
            ("TypeUnsignedByte", UBYTE, FIXED, 0),
            ("TypeShort", SHORT, FIXED, 0),
            ("TypeUnsignedShort", USHORT, FIXED, 0),
            ("TypeLong", LONG, FIXED, 0),
            ("TypeUnsignedLong", ULONG, FIXED, 0),
            ("TypeLongLong", LONGLONG, FIXED, 0),
            ("TypeCurrency", CURRENCY, FIXED, 0),
            ("TypeSingle", SINGLE, FIXED, 0),
            ("TypeDouble", DOUBLE, FIXED, 0),
            ("TypeDateTime", DATETIME, FIXED, 0),
            ("TypeBinary", BINARY, 0, 0),
            ("TypeLongBinary", LONGBINARY, TAGGED, 0),
            ("TypeText", TEXT, 0, WESTERN),
            ("TypeLongText", LONGTEXT, TAGGED, UNICODE),
            ("TypeGuid", GUID, FIXED, 0),
        ],
        [
            stamp(T1, 3, 7)
            | {
                "TypeBit": b"\x01",
                "TypeUnsignedByte": b"\xff",
                "TypeShort": int_bytes(-32768, 2),
                "TypeUnsignedShort": int_bytes(65535, 2, signed=False),
                "TypeLong": int_bytes(-(2**31), 4),
                "TypeUnsignedLong": int_bytes(2**32 - 1, 4, signed=False),
                "TypeLongLong": int_bytes(2**63 - 1, 8),
                "TypeCurrency": int_bytes(-(2**63), 8),
                "TypeSingle": struct.pack("<f", 1.5),
                "TypeDouble": struct.pack("<d", -2.25),
                "TypeDateTime": ole_date(T3),
                "TypeBinary": bytes.fromhex("00ff10"),
                "TypeLongBinary": bytes.fromhex("deadbeef") * 3,
                "TypeText": "plain".encode("cp1252"),
                "TypeLongText": utf16("日本語 text"),
                "TypeGuid": uuid_bytes("0A1B2C3D-4E5F-6071-8293-A4B5C6D7E8F9"),
            },
            stamp(T2, 4, 7),
            {"TypeLong": int_bytes(7, 4)},  # no TimeStamp, AppId or UserId: the common columns are null
        ],
    )
    engine.close()


def leave_dirty(directory: Path) -> None:
    """Attach the clean database again, add a table and exit without closing: the header keeps the dirty-shutdown state."""
    engine = Engine(directory, create=False)
    table, ids = engine.create_table(
        "{DD6636C4-8929-4683-974E-22C046A43763}",
        [*common(), ("InterfaceLuid", LONGLONG, FIXED, 0), ("ConnectedTime", LONG, FIXED, 0)],
    )
    engine.begin()
    engine.insert(table, ids, stamp(T3, 3, 7) | {"ConnectedTime": int_bytes(60, 4)})
    engine.commit()
    engine.begin()
    engine.insert(table, ids, stamp(T3, 4, 7) | {"ConnectedTime": int_bytes(120, 4)})
    print("exiting without JetTerm", directory, flush=True)
    os._exit(0)  # noqa: SLF001 -- the point is to leave the database unclosed


def uuid_bytes(text: str) -> bytes:
    import uuid

    return uuid.UUID(text).bytes_le


if __name__ == "__main__":
    main()
