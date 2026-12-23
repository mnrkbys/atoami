# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic files of the older browser versions for BRW-075 (docs/design/14-quality-and-ops.md 14.27; ADR-0159).

Each table has the columns its version's ``CREATE TABLE`` or ``ALTER TABLE`` gave it, taken from the browsers' sources
(``top_sites_database.cc``, ``nsPermissionManager.cpp``, ``nsDownloadManager.cpp``, ``storage-mozStorage.js``). Every value is made up here.
"""

from __future__ import annotations

from contextlib import closing
from typing import TYPE_CHECKING

from tests.fixtures.browser.synthetic import WEBKIT_TRAP, connect, json_dump, write_text

if TYPE_CHECKING:
    from pathlib import Path

JPEG = bytes.fromhex("ffd8ffe000104a464946")
#: Microseconds and milliseconds of the same instant as ``WEBKIT_TRAP``'s neighbour, so the tests need not convert by hand.
PRTIME_US = 1_700_000_000_123_456
UNIX_MS = 1_700_000_000_456


def top_sites_v3(path: Path, *, version: int = 3) -> Path:
    """A ``Top Sites`` of version 2 (no ``last_forced``) or 3: a row with a thumbnail, a pinned row, and a row whose ``last_updated`` is 0."""
    with closing(connect(path)) as db:
        db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
        db.execute("INSERT INTO meta VALUES ('version', ?)", (str(version),))
        forced = ", last_forced INTEGER DEFAULT 0" if version >= 3 else ""  # noqa: PLR2004 -- the version that added last_forced
        db.execute(
            "CREATE TABLE thumbnails (url LONGVARCHAR PRIMARY KEY, url_rank INTEGER, title LONGVARCHAR, thumbnail BLOB, redirects LONGVARCHAR,"
            " boring_score DOUBLE DEFAULT 1.0, good_clipping INTEGER DEFAULT 0, at_top INTEGER DEFAULT 0, last_updated INTEGER DEFAULT 0,"
            f" load_completed INTEGER DEFAULT 0{forced})"
        )
        marks = "?, " * 10 + ("?" if version >= 3 else "")  # noqa: PLR2004
        marks = marks.rstrip(", ")
        rows: list[tuple[object, ...]] = [
            ("https://example.test/a", 0, "Page A", JPEG, "https://example.test/a0 https://example.test/a1", 0.25, 1, 1, WEBKIT_TRAP, 1),
            ("https://example.test/none", 1, "No thumbnail", None, "", 1.0, 0, 0, 0, 0),
        ]
        if version >= 3:  # noqa: PLR2004
            # A version 3 row also has last_forced; a pinned row (rank -1) was pinned at the time it holds.
            rows = [(*rows[0], 0), (*rows[1], 0)]
            rows.append(("https://example.test/pinned", -1, "Pinned", b"\x00", "", 0.5, 0, 0, WEBKIT_TRAP, 1, WEBKIT_TRAP + 1_000_000))
        for row in rows:
            db.execute(f"INSERT INTO thumbnails VALUES ({marks})", row)
        db.commit()
    return path


def hosts_table(path: Path, *, version: int) -> Path:
    """A ``permissions.sqlite`` of version 1 (4 columns), 3, 4, 7 (with ``moz_perms`` and ``moz_hosts_is_backup``) or 9 (an empty ``moz_hosts``)."""
    columns = ["id INTEGER PRIMARY KEY", "host TEXT", "type TEXT", "permission INTEGER"]
    if version >= 2:  # noqa: PLR2004 -- the version that added expireType and expireTime
        columns += ["expireType INTEGER", "expireTime INTEGER"]
    if version >= 3:  # noqa: PLR2004
        columns += ["appId INTEGER", "isInBrowserElement INTEGER"]
    if version >= 4:  # noqa: PLR2004
        columns += ["modificationTime INTEGER"]
    rows = [(1, "old.test", "cookie", 1), (2, "other.test", "popup", 2)]
    extra = {
        2: [(0, 0), (1, UNIX_MS + 100_000)],
        3: [(0, 0, 0, 0), (1, UNIX_MS + 100_000, 7, 1)],
        4: [(0, 0, 0, 0, 0), (1, UNIX_MS + 100_000, 7, 1, UNIX_MS)],
    }
    with closing(connect(path)) as db:
        db.execute(f"CREATE TABLE moz_hosts ({', '.join(columns)})")
        if version in (7, 9):
            db.execute(
                "CREATE TABLE moz_perms (id INTEGER PRIMARY KEY, origin TEXT, type TEXT, permission INTEGER, expireType INTEGER, expireTime INTEGER,"
                " modificationTime INTEGER)"
            )
        if version == 7:  # noqa: PLR2004
            db.execute("CREATE TABLE moz_hosts_is_backup (dummy INTEGER PRIMARY KEY)")
        if version != 9:  # noqa: PLR2004
            kind = min(version, 4) if version != 7 else 4  # noqa: PLR2004
            for row, more in zip(rows, extra.get(kind, [(), ()]), strict=True):
                # A version 7 file keeps the version 4 columns of the rows it copied.
                db.execute(f"INSERT INTO moz_hosts VALUES ({', '.join('?' * len(columns))})", (*row, *more))
        db.execute(f"PRAGMA user_version = {version}")
        db.commit()
    return path


def permissions_without_hosts(path: Path) -> Path:
    """A ``permissions.sqlite`` with ``moz_perms`` only."""
    with closing(connect(path)) as db:
        db.execute("CREATE TABLE moz_perms (id INTEGER PRIMARY KEY, origin TEXT, type TEXT, permission INTEGER)")
        db.execute("PRAGMA user_version = 9")
        db.commit()
    return path


def downloads(path: Path, *, version: int) -> Path:
    """A ``downloads.sqlite`` of version 2, 8 or 9: each version added columns (``guid`` in 9; ``mimeType`` and the next two in 7; ``autoResume`` in 8)."""
    columns = ["id INTEGER PRIMARY KEY", "name TEXT", "source TEXT", "target TEXT", "startTime INTEGER", "endTime INTEGER", "state INTEGER"]
    values: list[object] = [1, "file.zip", "https://example.test/file.zip", "file:///C:/Users/alice/file.zip", PRTIME_US, PRTIME_US + 5_000_000, 1]
    if version >= 3:  # noqa: PLR2004
        columns += ["referrer TEXT", "entityID TEXT", "tempPath TEXT", "currBytes INTEGER NOT NULL DEFAULT 0", "maxBytes INTEGER NOT NULL DEFAULT -1"]
        values += ["https://example.test/", "etag-1", "C:\\Users\\alice\\file.zip.part", 100, 100]
    if version >= 7:  # noqa: PLR2004
        columns += ["mimeType TEXT", "preferredApplication TEXT", "preferredAction INTEGER NOT NULL DEFAULT 0"]
        values += ["application/zip", "C:\\Tools\\unzip.exe", 2]
    if version >= 8:  # noqa: PLR2004
        columns += ["autoResume INTEGER NOT NULL DEFAULT 0"]
        values += [1]
    if version >= 9:  # noqa: PLR2004
        columns += ["guid TEXT"]
        values += ["guid-1"]
    with closing(connect(path)) as db:
        db.execute(f"CREATE TABLE moz_downloads ({', '.join(columns)})")
        db.execute(f"INSERT INTO moz_downloads VALUES ({', '.join('?' * len(columns))})", values)
        # A download that has not ended has endTime 0.
        db.execute(
            "INSERT INTO moz_downloads (id, name, source, target, startTime, endTime, state) VALUES (2, 'part.zip', 'https://example.test/part.zip', 'file:///C:/part.zip', ?, 0, 4)",
            (PRTIME_US,),
        )
        db.execute(f"PRAGMA user_version = {version}")
        db.commit()
    return path


def disabled_hosts_json(path: Path, hosts: object, *, key: bool = True) -> Path:
    """A ``logins.json`` whose ``disabledHosts`` is ``hosts`` (left out when ``key`` is false)."""
    document: dict[str, object] = {"nextId": 1, "logins": [], "version": 2}
    if key:
        document["disabledHosts"] = hosts
    return write_text(path, json_dump(document))


def signons(path: Path, *, version: int) -> Path:
    """A ``signons.sqlite`` of version 1 (no ``guid``, ``encType`` or times), 4 or 5 (``moz_deleted_logins``)."""
    columns = [
        "id INTEGER PRIMARY KEY",
        "hostname TEXT NOT NULL",
        "httpRealm TEXT",
        "formSubmitURL TEXT",
        "usernameField TEXT NOT NULL",
        "passwordField TEXT NOT NULL",
        "encryptedUsername TEXT NOT NULL",
        "encryptedPassword TEXT NOT NULL",
    ]
    values: list[object] = [1, "https://example.test", None, "https://example.test", "user", "pass", "MDIE-user", "MDIE-pass"]
    if version >= 2:  # noqa: PLR2004
        columns += ["guid TEXT"]
        values += ["{guid-1}"]
    if version >= 3:  # noqa: PLR2004
        columns += ["encType INTEGER"]
        values += [1]
    if version >= 4:  # noqa: PLR2004
        columns += ["timeCreated INTEGER", "timeLastUsed INTEGER", "timePasswordChanged INTEGER", "timesUsed INTEGER"]
        values += [UNIX_MS, UNIX_MS + 1000, 0, 3]
    with closing(connect(path)) as db:
        db.execute(f"CREATE TABLE moz_logins ({', '.join(columns)})")
        db.execute(f"INSERT INTO moz_logins VALUES ({', '.join('?' * len(columns))})", values)
        db.execute("CREATE TABLE moz_disabledHosts (id INTEGER PRIMARY KEY, hostname TEXT UNIQUE ON CONFLICT REPLACE)")
        db.execute("INSERT INTO moz_disabledHosts VALUES (1, 'https://never.test')")
        if version >= 5:  # noqa: PLR2004
            db.execute("CREATE TABLE moz_deleted_logins (id INTEGER PRIMARY KEY, guid TEXT, timeDeleted INTEGER)")
            db.execute("INSERT INTO moz_deleted_logins VALUES (1, '{guid-gone}', ?)", (UNIX_MS + 2000,))
            db.execute("INSERT INTO moz_deleted_logins VALUES (2, '{guid-untimed}', 0)")
        db.execute(f"PRAGMA user_version = {version}")
        db.commit()
    return path
