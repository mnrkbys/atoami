# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a script run on Windows to make the fixtures, not a module of a package
"""Write the synthetic WebCacheV01.dat fixtures of the BRW-078 tests with the Windows ESE engine (esent.dll).

Run it on Windows (docs/design/14-quality-and-ops.md 14.27)::

    uv run --no-project --python 3.13 generate.py <output directory>

It writes ``clean/WebCacheV01.dat`` (closed with JetTerm: shutdown state 3) and ``dirty/WebCacheV01.dat`` with its ``V01*.log`` (the same
content, then a container added and an exit without JetTerm: shutdown state 2, as a database copied while Windows is using it. The added
container is only in the transaction logs, so a reader that does not apply them does not see it).
Every value is made up here; nothing comes from a real host. The tables follow the shapes the samples of ADR-0160 show: ``Containers``, the
25 columns of every ``Container_<id>``, ``CookieEntryEx_<n>`` and ``HstsEntryEx_<n>``. The cases below that are meant to differ from them are
named in a comment. The data is module-level so the tests can compare against the values this script sets; only :class:`Engine` needs Windows.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import struct
import sys
from ctypes import Structure, byref, c_size_t, c_ulong, c_ushort, c_wchar_p
from datetime import UTC, datetime, timedelta
from pathlib import Path

# ESE column types and flags (JET_coltyp*, JET_bitColumn*).
BIT, UBYTE, SHORT, LONG, CURRENCY, SINGLE, DOUBLE, DATETIME, BINARY, TEXT, LONGBINARY, LONGTEXT, ULONG, LONGLONG, GUID, USHORT = (
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17,
)  # fmt: skip
FIXED, TAGGED = 0x1, 0x2
UNICODE = 1200
DATABASE = "WebCacheV01.dat"
BASE_NAME = "V01"
PAGE_SIZE = 32768
LOG_FILE_KIB = 512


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


def filetime(moment: datetime) -> bytes:
    """A FILETIME (100 ns since 1601-01-01 UTC) as the 8 bytes of a LongLong column."""
    ticks = (moment - datetime(1601, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1) * 10
    return struct.pack("<q", ticks)


def utf16(text: str) -> bytes:
    return text.encode("utf-16-le")


def int_bytes(value: int, size: int) -> bytes:
    return value.to_bytes(size, "little", signed=True)


def uint(value: int) -> bytes:
    """An UnsignedLong: 4 bytes, unsigned."""
    return value.to_bytes(4, "little", signed=False)


T1 = datetime(2026, 10, 1, 12, 0, 0, 123456, tzinfo=UTC)
T2 = datetime(2026, 10, 2, 8, 30, 15, tzinfo=UTC)
T3 = datetime(2026, 10, 3, 23, 59, 59, tzinfo=UTC)
#: The host's local time of ``T1`` in a zone five hours behind UTC: what a ``MSHist01…`` container's ModifiedTime holds (ADR-0160).
LOCAL_T1 = T1 - timedelta(hours=5)
#: The largest int64, which is no time (the ``:version`` row of an ``HstsEntryEx`` table, and a damaged value elsewhere).
MAX_TICKS = struct.pack("<q", 0x7FFFFFFFFFFFFFFF)
ZERO_TICKS = struct.pack("<q", 0)

ROOT = "C:\\Users\\alice\\AppData\\Local\\Microsoft\\Windows\\"
EDGE_DOWNLOADS = (
    "C:\\Users\\alice\\AppData\\Local\\Packages\\Microsoft.MicrosoftEdge_8wekyb3d8bbwe\\AC\\MicrosoftEdge\\User\\Default\\DownloadHistory\\"
)
EDGE_PARTITION = "S-1-15-2-3333333333-4444444444-5555555555-6666666666-7777777777-8888888888-9999999999"
APP_PARTITION = "S-1-15-2-1111111111-2222222222-3333333333-4444444444-5555555555-6666666666-7777777777"

# (name, type, flags, code page); the 25 columns of every ``Container_<id>`` in the order the samples list them.
Columns = list[tuple[str, int, int, int]]
CONTAINER_COLUMNS: Columns = [
    ("EntryId", LONGLONG, FIXED, 0),
    ("ContainerId", LONGLONG, FIXED, 0),
    ("CacheId", LONGLONG, FIXED, 0),
    ("UrlHash", LONGLONG, FIXED, 0),
    ("SecureDirectory", ULONG, FIXED, 0),
    ("FileSize", LONGLONG, FIXED, 0),
    ("Type", ULONG, FIXED, 0),
    ("Flags", ULONG, FIXED, 0),
    ("AccessCount", ULONG, FIXED, 0),
    ("SyncTime", LONGLONG, FIXED, 0),
    ("CreationTime", LONGLONG, FIXED, 0),
    ("ExpiryTime", LONGLONG, FIXED, 0),
    ("ModifiedTime", LONGLONG, FIXED, 0),
    ("AccessedTime", LONGLONG, FIXED, 0),
    ("PostCheckTime", LONGLONG, FIXED, 0),
    ("SyncCount", ULONG, FIXED, 0),
    ("ExemptionDelta", ULONG, FIXED, 0),
    ("Url", LONGTEXT, TAGGED, UNICODE),
    ("Filename", LONGTEXT, TAGGED, UNICODE),
    ("FileExtension", LONGTEXT, TAGGED, UNICODE),
    ("RequestHeaders", LONGBINARY, TAGGED, 0),
    ("ResponseHeaders", LONGBINARY, TAGGED, 0),
    ("RedirectUrl", LONGTEXT, TAGGED, UNICODE),
    ("Group", LONGBINARY, TAGGED, 0),
    ("ExtraData", LONGBINARY, TAGGED, 0),
]
CONTAINERS_COLUMNS: Columns = [
    ("ContainerId", LONGLONG, FIXED, 0),
    ("SetId", ULONG, FIXED, 0),
    ("Flags", ULONG, FIXED, 0),
    ("Size", LONGLONG, FIXED, 0),
    ("Limit", LONGLONG, FIXED, 0),
    ("LastScavengeTime", LONGLONG, FIXED, 0),
    ("EntryMaxAge", ULONG, FIXED, 0),
    ("LastAccessTime", LONGLONG, FIXED, 0),
    ("Name", TEXT, 0, UNICODE),
    ("PartitionId", LONGTEXT, TAGGED, UNICODE),
    ("Directory", LONGTEXT, TAGGED, UNICODE),
    ("SecureDirectories", LONGTEXT, TAGGED, UNICODE),
    ("SecureUsage", LONGBINARY, TAGGED, 0),
    ("Group", LONGBINARY, TAGGED, 0),
]
COOKIE_COLUMNS: Columns = [
    ("EntryId", LONGLONG, FIXED, 0),
    ("MinimizedRDomainHash", LONGLONG, FIXED, 0),
    ("MinimizedRDomainLength", ULONG, FIXED, 0),
    ("Flags", ULONG, FIXED, 0),
    ("Expires", LONGLONG, FIXED, 0),
    ("LastModified", LONGLONG, FIXED, 0),
    ("Reserved", LONGLONG, FIXED, 0),
    ("CookieHash", LONGBINARY, TAGGED, 0),
    ("RDomain", LONGTEXT, TAGGED, UNICODE),
    ("Path", LONGTEXT, TAGGED, UNICODE),
    ("Name", LONGBINARY, TAGGED, 0),
    ("Value", LONGBINARY, TAGGED, 0),
]
HSTS_COLUMNS: Columns = [
    ("EntryId", LONGLONG, FIXED, 0),
    ("MinimizedRDomainHash", LONGLONG, FIXED, 0),
    ("MinimizedRDomainLength", ULONG, FIXED, 0),
    ("IncludeSubdomains", ULONG, FIXED, 0),
    ("Expires", LONGLONG, FIXED, 0),
    ("LastTimeUsed", LONGLONG, FIXED, 0),
    ("RDomain", LONGTEXT, TAGGED, UNICODE),
]

# (ContainerId, Name, Directory, PartitionId, has a table). The containers without a table are named in Containers and have no row source.
CONTAINERS = [
    (1, "History", ROOT + "History\\History.IE5\\", "", True),
    (2, "MSHist012026100120261002", ROOT + "History\\History.IE5\\MSHist012026100120261002\\", "", True),
    (3, "Content", ROOT + "INetCache\\IE\\", "", True),
    (4, "iedownload", ROOT + "IEDownloadHistory\\", "", True),
    (5, "MicrosoftEdge_DNTException", ROOT + "AC\\MicrosoftEdge\\DNTException\\", APP_PARTITION, False),  # no table
    (6, "Cookies", ROOT + "INetCookies\\", "", False),  # the cookies moved to CookieEntryEx_<n>: no table
    (7, "MicrosoftEdge_Content", ROOT + "AC\\#!001\\MicrosoftEdge\\Cache\\", APP_PARTITION, True),  # an app's container, and no FileExtension
    # Legacy Edge's download history: the Directory holds the package name, which is what tells its ResponseHeaders layout from IE's.
    (9, "iedownload", EDGE_DOWNLOADS, EDGE_PARTITION, True),
]


def head(*, nul: bool = True) -> bytes:
    """The fixed head of an ``iedownload`` ResponseHeaders (its meaning is unknown). With ``nul`` it ends in a NUL code unit, as a real head holds
    NULs, so it is an element of its own; without, it joins the first string and adds no element."""
    return b"\x01\x01\x01\x01\x01\x01\x00\x00" if nul else b"\x01\x01\x01\x01\x01\x01\x01\x01"


def strings(*texts: str) -> bytes:
    """NUL-terminated UTF-16LE strings in a row."""
    return b"".join(utf16(text) + b"\x00\x00" for text in texts)


DOWNLOAD_PATH = "C:\\Users\\alice\\Downloads\\"
#: The ResponseHeaders of the ``iedownload`` rows. IE: referrer, MIME type, temporary file, source URL, saved path. Legacy Edge: publisher,
#: referrer, temporary file, source URL, saved path. Fewer than five elements give no value; an odd length drops the last byte.
IE_STRINGS = ("https://example.test/ref", "application/zip", DOWNLOAD_PATH + "f.zip.partial", "https://example.test/f.zip", DOWNLOAD_PATH + "f.zip")
RESPONSE_IE = head() + strings(*IE_STRINGS)
EDGE_STRINGS = (
    "Example Publisher",
    "https://example.test/eref",
    DOWNLOAD_PATH + "e.zip.partial",
    "https://example.test/e.zip",
    DOWNLOAD_PATH + "e.zip",
)
RESPONSE_EDGE = head() + strings(*EDGE_STRINGS)
RESPONSE_EDGE_NO_PUBLISHER = head() + strings("", *EDGE_STRINGS[1:])  # the publisher is empty in some rows
RESPONSE_FOUR = head(nul=False) + strings(*IE_STRINGS[1:2], *IE_STRINGS[2:])  # the head joins the first string: four elements
RESPONSE_ODD = RESPONSE_IE + b"\x7f"  # a stray last byte after the final NUL, which is dropped


def entry(entry_id: int, container: int, url: str, **more: bytes) -> dict[str, bytes]:
    """A ``Container_<id>`` row; ``more`` sets or replaces columns by name (the value is already bytes)."""
    row = {
        "EntryId": int_bytes(entry_id, 8),
        "ContainerId": int_bytes(container, 8),
        "CacheId": int_bytes(entry_id * 10, 8),
        "UrlHash": int_bytes(0x1122334455667788 + entry_id, 8),
        "SecureDirectory": uint(entry_id),
        "FileSize": int_bytes(1000 * entry_id, 8),
        "Type": uint(0),
        "Flags": uint(0),
        "AccessCount": uint(entry_id),
        "SyncTime": filetime(T1),
        "CreationTime": filetime(T1),
        "ExpiryTime": filetime(T3),
        "ModifiedTime": filetime(T2),
        "AccessedTime": filetime(T2),
        "PostCheckTime": filetime(T3),
        "SyncCount": uint(1),
        "ExemptionDelta": uint(0),
        "Url": utf16(url),
    }
    return row | more


ROWS: dict[int, list[dict[str, bytes]]] = {
    1: [
        entry(1, 1, "Visited: alice@https://example.test/a"),
        # ExpiryTime 0 is no time; PostCheckTime is the largest int64, which is none either.
        entry(2, 1, "Visited: alice@https://example.test/b", ExpiryTime=ZERO_TICKS, PostCheckTime=MAX_TICKS),
    ],
    # A MSHist01… container's ModifiedTime is the host's local time (five hours behind the UTC AccessedTime and SyncTime here).
    2: [
        entry(
            3, 2, ":2026100120261002: alice@https://example.test/c", ModifiedTime=filetime(LOCAL_T1), AccessedTime=filetime(T1), SyncTime=filetime(T1)
        )
    ],
    3: [
        entry(
            4,
            3,
            "https://example.test/c.js",
            Filename=utf16("c[1].js"),
            FileExtension=utf16("js"),
            RedirectUrl=utf16("https://example.test/c2.js"),
            RequestHeaders=b"GET /c.js HTTP/1.1\r\n",
            ResponseHeaders=b"HTTP/1.1 200 OK\r\n",
            Group=bytes.fromhex("0102"),
            ExtraData=bytes.fromhex("deadbeef"),
            UnknownColumn=int_bytes(77, 4),  # a column the catalog does not declare (only this table has it)
        ),
    ],
    4: [
        entry(5, 4, "iedownload:{11111111-2222-3333-4444-555555555555}", ResponseHeaders=RESPONSE_IE),
        entry(6, 4, "iedownload:{22222222-3333-4444-5555-666666666666}", ResponseHeaders=RESPONSE_FOUR),
        entry(7, 4, "iedownload:{33333333-4444-5555-6666-777777777777}", ResponseHeaders=RESPONSE_ODD),
        entry(8, 4, "iedownload:{44444444-5555-6666-7777-888888888888}"),  # no ResponseHeaders at all
    ],
    7: [entry(9, 7, "https://app.example.test/x")],
    9: [
        entry(12, 9, "iedownload:{55555555-6666-7777-8888-999999999999}", ResponseHeaders=RESPONSE_EDGE),
        entry(13, 9, "iedownload:{66666666-7777-8888-9999-000000000000}", ResponseHeaders=RESPONSE_EDGE_NO_PUBLISHER),
    ],
}
#: Container_3 has one more column than the others, and Container_7 lacks FileExtension.
EXTRA_COLUMNS = {3: [("UnknownColumn", LONG, FIXED, 0)]}
MISSING_COLUMNS = {7: {"FileExtension"}}

COOKIES: dict[int, list[dict[str, bytes]]] = {
    1: [
        {
            "EntryId": int_bytes(1, 8),
            "Flags": uint(0x2000),
            "RDomain": utf16("com.example.www"),
            "Path": utf16("/"),
            "Name": b"NAME\x00",
            "Value": b"value\x00",
            "CookieHash": bytes.fromhex("0102030405060708"),
            "Reserved": int_bytes(0, 8),
            "Expires": filetime(T3),
            "LastModified": filetime(T2),
            "MinimizedRDomainHash": int_bytes(1234567890123, 8),
            "MinimizedRDomainLength": uint(11),
        },
        # A value that is not UTF-8, and an Expires of 0.
        {
            "EntryId": int_bytes(2, 8),
            "RDomain": utf16("com.example"),
            "Path": utf16("/p"),
            "Name": b"bin\x00",
            "Value": b"\xff\xfe\x00",
            "Expires": ZERO_TICKS,
            "LastModified": filetime(T1),
        },
    ],
    2: [
        {
            "EntryId": int_bytes(3, 8),
            "RDomain": utf16("net.example"),
            "Path": utf16("/"),
            "Name": b"other\x00",
            "Value": b"\x00",
            "LastModified": filetime(T3),
        }
    ],
}
HSTS: dict[int, list[dict[str, bytes]]] = {
    1: [
        # Every HstsEntryEx table starts with a ``:version`` row whose times are the largest int64.
        {"EntryId": int_bytes(1, 8), "RDomain": utf16(":version"), "Expires": MAX_TICKS, "LastTimeUsed": MAX_TICKS},
        {
            "EntryId": int_bytes(2, 8),
            "RDomain": utf16("com.example"),
            "IncludeSubdomains": uint(1),
            "MinimizedRDomainHash": int_bytes(99, 8),
            "MinimizedRDomainLength": uint(11),
            "Expires": filetime(T3),
            "LastTimeUsed": filetime(T2),
        },
    ],
}
#: The container the dirty database adds in its logs only, with one committed row; the row of the open transaction is undone.
DIRTY_CONTAINER = (8, "DirtyOnly", ROOT + "History\\DirtyOnly\\", "", True)


class Engine:
    """One ESE instance with one session and one attached database, and the few calls the fixtures need."""

    def __init__(self, directory: Path, *, create: bool) -> None:
        self.directory = directory
        self.ese = ctypes.WinDLL("esent.dll")  # type: ignore[attr-defined]  # Windows only
        self.instance = c_size_t(0)
        self.session = c_size_t(0)
        self.database = c_ulong(0)
        self.check("SetPageSize", self.ese.JetSetSystemParameterW(None, c_size_t(0), c_ulong(64), c_size_t(PAGE_SIZE), None))
        self.check("CreateInstance", self.ese.JetCreateInstanceW(byref(self.instance), c_wchar_p(f"webcachegen-{os.getpid()}")))
        for parameter, path in ((0, f"{directory}\\"), (1, f"{directory}\\tmp\\"), (2, f"{directory}\\")):
            self.check(
                "SetPath", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(parameter), c_size_t(0), c_wchar_p(path))
            )
        self.check("BaseName", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(3), c_size_t(0), c_wchar_p(BASE_NAME)))
        # 512 KiB logs, as the samples have (V01*.log are 524288 bytes): a 64 KiB log is too small for 32 KiB pages (JetInit -1328).
        self.check("LogFileSize", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(11), c_size_t(LOG_FILE_KIB), None))
        self.check("Init", self.ese.JetInit(byref(self.instance)))
        self.check("BeginSession", self.ese.JetBeginSessionW(self.instance, byref(self.session), None, None))
        path = c_wchar_p(f"{directory}\\{DATABASE}")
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

    def create_table(self, name: str, columns: Columns) -> tuple[c_size_t, dict[str, int]]:
        table = c_size_t(0)
        self.begin()
        self.check("CreateTable", self.ese.JetCreateTableW(self.session, self.database, c_wchar_p(name), c_ulong(0), c_ulong(100), byref(table)))
        ids: dict[str, int] = {}
        # No index: the rows are read in the order they were inserted, which is all the tests need.
        for column, coltyp, grbit, codepage in columns:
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

    def fill(self, name: str, columns: Columns, rows: list[dict[str, bytes]]) -> None:
        table, ids = self.create_table(name, columns)
        self.begin()
        for row in rows:
            self.insert(table, ids, row)
        self.commit()
        self.check("CloseTable", self.ese.JetCloseTable(self.session, table))

    def close(self) -> None:
        self.check("CloseDatabase", self.ese.JetCloseDatabase(self.session, self.database, c_ulong(0)))
        self.check("DetachDatabase", self.ese.JetDetachDatabaseW(self.session, c_wchar_p(f"{self.directory}\\{DATABASE}")))
        self.check("EndSession", self.ese.JetEndSession(self.session, c_ulong(0)))
        self.check("Term", self.ese.JetTerm(self.instance))


def container_row(container: tuple[int, str, str, str, bool]) -> dict[str, bytes]:
    number, name, directory, partition, _ = container
    row = {
        "ContainerId": int_bytes(number, 8),
        "SetId": uint(1),
        "Flags": uint(0),
        "Size": int_bytes(0, 8),
        "Limit": int_bytes(0, 8),
        # The times of this table are not stored (10.11), so they only need to look like times.
        "LastScavengeTime": filetime(T2),
        "EntryMaxAge": uint(86400),
        "LastAccessTime": filetime(T3),
        "Name": utf16(name),
        "Directory": utf16(directory),
    }
    return row | ({"PartitionId": utf16(partition)} if partition else {})


def container_columns(number: int) -> Columns:
    skipped = MISSING_COLUMNS.get(number, set())
    return [column for column in CONTAINER_COLUMNS if column[0] not in skipped] + EXTRA_COLUMNS.get(number, [])


def build(directory: Path) -> None:
    """The clean database: every table below, then a detach and JetTerm."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    engine = Engine(directory, create=True)
    engine.fill("Containers", CONTAINERS_COLUMNS, [container_row(container) for container in CONTAINERS])
    for number, rows in ROWS.items():
        engine.fill(f"Container_{number}", container_columns(number), rows)
    for number, rows in COOKIES.items():
        engine.fill(f"CookieEntryEx_{number}", COOKIE_COLUMNS, rows)
    for number, rows in HSTS.items():
        engine.fill(f"HstsEntryEx_{number}", HSTS_COLUMNS, rows)
    engine.close()


def leave_dirty(directory: Path) -> None:
    """Attach the clean database again, add a container and exit without closing: the header keeps the dirty-shutdown state."""
    engine = Engine(directory, create=False)
    containers = c_size_t(0)
    engine.check(
        "OpenTable",
        engine.ese.JetOpenTableW(engine.session, engine.database, c_wchar_p("Containers"), None, c_ulong(0), c_ulong(0), byref(containers)),
    )
    ids = {}
    for column, *_ in CONTAINERS_COLUMNS:
        info = COLUMNDEF(ctypes.sizeof(COLUMNDEF), 0, 0, 0, 0, 0, 0, 0, 0)
        engine.check(
            "ColumnInfo " + column,
            engine.ese.JetGetTableColumnInfoW(engine.session, containers, c_wchar_p(column), byref(info), c_ulong(ctypes.sizeof(info)), c_ulong(0)),
        )
        ids[column] = info.columnid
    engine.begin()
    engine.insert(containers, ids, container_row(DIRTY_CONTAINER))
    engine.commit()
    table, table_ids = engine.create_table("Container_8", CONTAINER_COLUMNS)
    engine.begin()
    engine.insert(table, table_ids, entry(10, 8, "Visited: alice@https://dirty.example.test/committed"))
    engine.commit()
    engine.begin()
    engine.insert(table, table_ids, entry(11, 8, "Visited: alice@https://dirty.example.test/open"))
    print("exiting without JetTerm", directory, flush=True)
    os._exit(0)  # noqa: SLF001 -- the point is to leave the database unclosed


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    build(out / "clean")
    shutil.rmtree(out / "dirty", ignore_errors=True)
    shutil.copytree(out / "clean", out / "dirty")
    leave_dirty(out / "dirty")


if __name__ == "__main__":
    main()
