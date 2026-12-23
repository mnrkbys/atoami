# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic browser files for tests/test_browser_runner.py (docs/design/14-quality-and-ops.md 14.27).

Every value is made up here: no URL, name or time comes from a real user. The tables carry the columns the tests read, with
the names and types the browsers use; a column the catalog does not know is added by the case that needs it.

Times are chosen so that the integer conversion is told from the one through a float: ``WEBKIT_TRAP`` is a WebKit
microsecond value that is off by one microsecond when it goes through ``float`` (``2024-06-19T20:43:11.354559Z``).
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

WEBKIT_TRAP = 13363303391354559
WEBKIT_TRAP_ISO = "2024-06-19T20:43:11.354559Z"
WEBKIT_TRAP_UNIX_MS = 1718829791354
PRTIME_SAMPLE = 1700000000123456  # 2023-11-14T22:13:20.123456Z

CHROME_ROOT = "AppData/Local/Google/Chrome/User Data"
EDGE_ROOT = "AppData/Local/Microsoft/Edge/User Data"
FIREFOX_ROOT = "AppData/Roaming/Mozilla/Firefox"


def connect(path: Path) -> sqlite3.Connection:
    """A new database at ``path``: a file already there is replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    return sqlite3.connect(path)


def write_text(path: Path, text: str = "{}") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ----------------------------------------------------------------------
# Chromium
# ----------------------------------------------------------------------


def chromium_profile(directory: Path, *, preferences: str = "{}") -> Path:
    """A profile directory: ``Preferences`` is what makes a directory a Chromium profile."""
    write_text(directory / "Preferences", preferences)
    return directory


def chromium_history(path: Path, *, visits: int = 3, extra_visit_column: bool = False) -> Path:
    """A ``History`` database: ``visits`` visits of two URLs, a download with a three-URL chain and two search terms."""
    with closing(connect(path)) as db:
        db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
        db.execute("INSERT INTO meta VALUES ('version', '70')")
        db.execute(
            "CREATE TABLE urls (id INTEGER PRIMARY KEY AUTOINCREMENT, url LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER DEFAULT 0 NOT NULL,"
            " typed_count INTEGER DEFAULT 0 NOT NULL, last_visit_time INTEGER NOT NULL, hidden INTEGER DEFAULT 0 NOT NULL)"
        )
        db.execute(
            "CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER NOT NULL, visit_time INTEGER NOT NULL, from_visit INTEGER,"
            " transition INTEGER DEFAULT 0 NOT NULL, segment_id INTEGER, visit_duration INTEGER DEFAULT 0 NOT NULL"
            + (", note TEXT" if extra_visit_column else "")
            + ")"
        )
        db.execute("CREATE TABLE visit_source (id INTEGER PRIMARY KEY, source INTEGER NOT NULL)")
        db.execute("INSERT INTO urls VALUES (1, 'https://example.test/a', 'Page A', 2, 1, ?, 0)", (WEBKIT_TRAP,))
        db.execute("INSERT INTO urls VALUES (2, 'https://example.test/b', NULL, 1, 0, 0, 1)")
        for number in range(1, visits + 1):
            url = 1 if number % 3 else 2
            time = WEBKIT_TRAP if number == 1 else WEBKIT_TRAP + number * 1_000_000
            db.execute(
                "INSERT INTO visits (id, url, visit_time, from_visit, transition, visit_duration"
                + (", note" if extra_visit_column else "")
                + ") VALUES (?, ?, ?, ?, ?, ?"
                + (", 'n'" if extra_visit_column else "")
                + ")",
                (number, url, time, number - 1, 805306368, 1500000 + number),
            )
        # A visit whose URL row is gone: the join leaves url and title null.
        db.execute("INSERT INTO visits (id, url, visit_time, transition) VALUES (?, 99, 0, 0)", (visits + 1,))
        db.execute("INSERT INTO visit_source VALUES (1, 6)")
        db.execute(
            "CREATE TABLE downloads (id INTEGER PRIMARY KEY, guid VARCHAR NOT NULL, current_path LONGVARCHAR NOT NULL, target_path LONGVARCHAR NOT NULL,"
            " start_time INTEGER NOT NULL, received_bytes INTEGER NOT NULL, total_bytes INTEGER NOT NULL, state INTEGER NOT NULL,"
            " danger_type INTEGER NOT NULL, interrupt_reason INTEGER NOT NULL, hash BLOB NOT NULL, end_time INTEGER NOT NULL,"
            " opened INTEGER NOT NULL, last_access_time INTEGER NOT NULL, tab_url VARCHAR)"
        )
        db.execute(
            "CREATE TABLE downloads_url_chains (id INTEGER NOT NULL, chain_index INTEGER NOT NULL, url LONGVARCHAR NOT NULL, PRIMARY KEY (id, chain_index))"
        )
        db.execute(
            "INSERT INTO downloads VALUES (7, 'guid-7', 'C:\\\\tmp\\\\f.bin', 'C:\\\\dl\\\\f.bin', ?, 10, 20, 1, 0, 0, x'00ff10', ?, 0, 0, 'https://example.test/a')",
            (WEBKIT_TRAP, WEBKIT_TRAP + 5_000_000),
        )
        # The chain rows are inserted out of order: the value follows chain_index.
        for index, url in ((2, "https://example.test/dl3"), (0, "https://example.test/dl1"), (1, "https://example.test/dl2")):
            db.execute("INSERT INTO downloads_url_chains VALUES (7, ?, ?)", (index, url))
        db.execute("INSERT INTO downloads VALUES (8, 'guid-8', '', 'C:\\\\dl\\\\g.bin', 0, 0, 0, 0, 0, 0, x'', 0, 0, 0, NULL)")
        db.execute(
            "CREATE TABLE keyword_search_terms (keyword_id INTEGER NOT NULL, url_id INTEGER NOT NULL, term LONGVARCHAR NOT NULL, normalized_term LONGVARCHAR NOT NULL)"
        )
        db.execute("INSERT INTO keyword_search_terms VALUES (2, 1, 'Made Up Term', 'made up term')")
        db.execute("INSERT INTO keyword_search_terms VALUES (2, 5, 'orphan term', 'orphan term')")
        db.commit()
    return path


def chromium_cookies(path: Path, *, rows: int = 2, edge_column: bool = False) -> Path:
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE cookies (creation_utc INTEGER NOT NULL, host_key TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL,"
            " encrypted_value BLOB NOT NULL, path TEXT NOT NULL, expires_utc INTEGER NOT NULL, is_secure INTEGER NOT NULL,"
            " is_httponly INTEGER NOT NULL, last_access_utc INTEGER NOT NULL, last_update_utc INTEGER NOT NULL"
            + (", is_edgelegacycookie INTEGER" if edge_column else "")
            + ")"
        )
        for number in range(rows):
            db.execute(
                "INSERT INTO cookies VALUES (?, '.example.test', ?, '', x'763130aabbcc', '/', 0, 1, 1, ?, 0" + (", 0" if edge_column else "") + ")",
                (WEBKIT_TRAP + number, f"c{number}", WEBKIT_TRAP + 10 + number),
            )
        db.commit()
    return path


def chromium_logins(path: Path) -> Path:
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE logins (origin_url VARCHAR NOT NULL, username_value VARCHAR, password_value BLOB, signon_realm VARCHAR NOT NULL,"
            " date_created INTEGER NOT NULL, blacklisted_by_user INTEGER NOT NULL, times_used INTEGER, id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " date_last_used INTEGER, date_password_modified INTEGER)"
        )
        db.execute(
            "INSERT INTO logins VALUES ('https://example.test/login', 'user-a', x'7631300102', 'https://example.test/', ?, 0, 3, 1, ?, 0)",
            (WEBKIT_TRAP, WEBKIT_TRAP + 1),
        )
        db.execute("INSERT INTO logins VALUES ('https://never.test/', '', x'', 'https://never.test/', ?, 1, 0, 2, 0, 0)", (WEBKIT_TRAP,))
        db.commit()
    return path


def chromium_web_data(path: Path) -> Path:
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE autofill (name VARCHAR, value VARCHAR, value_lower VARCHAR, date_created INTEGER DEFAULT 0, date_last_used INTEGER DEFAULT 0, count INTEGER DEFAULT 1)"
        )
        db.execute("INSERT INTO autofill VALUES ('email', 'a@example.test', 'a@example.test', 1700000000, 1700000100, 4)")
        db.execute(
            "CREATE TABLE credit_cards (guid VARCHAR PRIMARY KEY, name_on_card VARCHAR, expiration_month INTEGER, expiration_year INTEGER,"
            " card_number_encrypted BLOB, date_modified INTEGER NOT NULL DEFAULT 0, origin VARCHAR DEFAULT '', use_count INTEGER NOT NULL DEFAULT 0,"
            " use_date INTEGER NOT NULL DEFAULT 0, billing_address_id VARCHAR, nickname VARCHAR)"
        )
        db.execute(
            "INSERT INTO credit_cards VALUES ('card-1', 'A. Example', 12, 2031, x'763130aabbcc', 1700000000, 'https://pay.example.test', 3, 1700000100, 'addr-1', 'work')"
        )
        db.execute("CREATE TABLE unmasked_credit_cards (id VARCHAR, card_number_encrypted BLOB)")
        db.execute("INSERT INTO unmasked_credit_cards VALUES ('card-1', x'00')")
        db.commit()
    return path


def chromium_tree(root: Path, *, user: str = "alice", browser_root: str = CHROME_ROOT, profiles: tuple[str, ...] = ("Default",)) -> Path:
    """``<root>/<user>/<browser_root>/`` with a ``Local State`` and one full set of databases in each profile."""
    base = root / user / browser_root
    write_text(base / "Local State")
    for name in profiles:
        directory = chromium_profile(base / name)
        chromium_history(directory / "History")
        chromium_cookies(directory / "Network" / "Cookies")
        chromium_logins(directory / "Login Data")
        chromium_web_data(directory / "Web Data")
    return base


# ----------------------------------------------------------------------
# Firefox
# ----------------------------------------------------------------------


def firefox_places(path: Path) -> Path:
    """A ``places.sqlite`` of version 41: two places, two visits, a download annotation pair, bookmarks and an input history."""
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0 NOT NULL, typed INTEGER DEFAULT 0 NOT NULL, last_visit_date INTEGER)"
        )
        db.execute(
            "CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY, from_visit INTEGER, place_id INTEGER, visit_date INTEGER, visit_type INTEGER, session INTEGER)"
        )
        db.execute("CREATE TABLE moz_anno_attributes (id INTEGER PRIMARY KEY, name VARCHAR(32) UNIQUE NOT NULL)")
        db.execute(
            "CREATE TABLE moz_annos (id INTEGER PRIMARY KEY, place_id INTEGER NOT NULL, anno_attribute_id INTEGER, content LONGVARCHAR, flags INTEGER DEFAULT 0, expiration INTEGER DEFAULT 0, type INTEGER DEFAULT 0, dateAdded INTEGER DEFAULT 0, lastModified INTEGER DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE moz_bookmarks (id INTEGER PRIMARY KEY, type INTEGER, fk INTEGER DEFAULT NULL, parent INTEGER, position INTEGER, title LONGVARCHAR, dateAdded INTEGER, lastModified INTEGER, guid TEXT)"
        )
        db.execute(
            "CREATE TABLE moz_inputhistory (place_id INTEGER NOT NULL, input LONGVARCHAR NOT NULL, use_count INTEGER, PRIMARY KEY (place_id, input))"
        )
        db.execute("INSERT INTO moz_places VALUES (1, 'https://example.test/ff-a', 'FF A', 2, 0, 1, ?)", (PRTIME_SAMPLE,))
        db.execute("INSERT INTO moz_places VALUES (2, 'https://example.test/ff-b', NULL, 0, 1, 0, NULL)")
        db.execute("INSERT INTO moz_historyvisits VALUES (1, 0, 1, ?, 1, 1)", (PRTIME_SAMPLE,))
        db.execute("INSERT INTO moz_historyvisits VALUES (2, 1, 1, ?, 2, 1)", (PRTIME_SAMPLE + 1,))
        db.execute("INSERT INTO moz_anno_attributes VALUES (1, 'downloads/destinationFileURI'), (2, 'downloads/metaData')")
        # Place 1 has a download with metaData; place 2 has one without; place 3 has metaData that is not JSON.
        db.execute("INSERT INTO moz_places VALUES (3, 'https://example.test/ff-c', 'FF C', 0, 0, 0, NULL)")
        db.execute("INSERT INTO moz_annos VALUES (1, 1, 1, 'file:///C:/dl/a.bin', 0, 4, 3, ?, 0)", (PRTIME_SAMPLE,))
        db.execute("""INSERT INTO moz_annos VALUES (2, 1, 2, '{"state":1,"endTime":1700000005123,"fileSize":10}', 0, 4, 3, 0, 0)""")
        db.execute("INSERT INTO moz_annos VALUES (3, 2, 1, 'file:///C:/dl/b.bin', 0, 4, 3, ?, 0)", (PRTIME_SAMPLE,))
        db.execute("INSERT INTO moz_annos VALUES (4, 3, 1, 'file:///C:/dl/c.bin', 0, 4, 3, 0, 0)")
        db.execute("INSERT INTO moz_annos VALUES (5, 3, 2, 'not json', 0, 4, 3, 0, 0)")
        db.execute("INSERT INTO moz_bookmarks VALUES (1, 2, NULL, 0, 0, 'Menu', ?, ?, 'guid-menu')", (PRTIME_SAMPLE, PRTIME_SAMPLE))
        db.execute("INSERT INTO moz_bookmarks VALUES (2, 1, 1, 1, 0, 'Bookmark A', ?, 0, 'guid-a')", (PRTIME_SAMPLE,))
        db.execute("INSERT INTO moz_inputhistory VALUES (1, 'made up input', 2)")
        db.execute("PRAGMA user_version = 41")
        db.commit()
    return path


def firefox_cookies(path: Path, *, user_version: int = 9, expiry: int = 1700000000) -> Path:
    """``cookies.sqlite`` with one cookie whose ``expiry`` is ``expiry`` (seconds before schema version 16, milliseconds from it on)."""
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, name TEXT, value TEXT, host TEXT, path TEXT, expiry INTEGER, lastAccessed INTEGER, creationTime INTEGER, isSecure INTEGER, isHttpOnly INTEGER)"
        )
        db.execute("INSERT INTO moz_cookies VALUES (1, 'sid', 'v', '.example.test', '/', ?, ?, ?, 1, 0)", (expiry, PRTIME_SAMPLE + 2, PRTIME_SAMPLE))
        db.execute(f"PRAGMA user_version = {user_version}")
        db.commit()
    return path


def firefox_form_history(path: Path) -> Path:
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE moz_formhistory (id INTEGER PRIMARY KEY, fieldname TEXT NOT NULL, value TEXT NOT NULL, timesUsed INTEGER, firstUsed INTEGER, lastUsed INTEGER, guid TEXT)"
        )
        db.execute("INSERT INTO moz_formhistory VALUES (1, 'q', 'made up', 2, ?, ?, 'g1')", (PRTIME_SAMPLE, PRTIME_SAMPLE + 5))
        db.execute("INSERT INTO moz_formhistory VALUES (2, 'q', 'no times', 1, NULL, 0, 'g2')")
        db.execute("PRAGMA user_version = 4")
        db.commit()
    return path


def firefox_profile(directory: Path, *, ini: bool = True) -> Path:
    """``profiles.ini`` beside ``Profiles/<name>`` (Windows) with ``places.sqlite``, ``cookies.sqlite`` and ``formhistory.sqlite``."""
    if ini:
        write_text(directory.parent.parent / "profiles.ini", "[Profile0]\nName=default\nPath=Profiles/" + directory.name + "\n")
    firefox_places(directory / "places.sqlite")
    firefox_cookies(directory / "cookies.sqlite")
    firefox_form_history(directory / "formhistory.sqlite")
    return directory


# ----------------------------------------------------------------------
# Damaged and in-flight databases (10.11「SQLiteのファイルの読み方」)
# ----------------------------------------------------------------------


@contextmanager
def open_transaction(path: Path, *, mode: str) -> Iterator[sqlite3.Connection]:
    """A connection with a transaction open that has spilled to the WAL or the journal, so copying the files copies an unfinished write."""
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute(f"PRAGMA journal_mode = {mode}")
        connection.execute("PRAGMA cache_size = 1")
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def copy_with_sidecars(source: Path, target: Path) -> Path:
    """Copy a database and the ``-wal``/``-journal`` beside it, as a collection tool copies a database that is being written."""
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    for suffix in ("-wal", "-journal"):
        sidecar = source.with_name(source.name + suffix)
        if sidecar.exists():
            shutil.copyfile(sidecar, target.with_name(target.name + suffix))
    return target


def corrupt_page(path: Path, page: int, *, page_size: int = 4096) -> None:
    """Overwrite one page of the database with zeros."""
    with path.open("r+b") as handle:
        handle.seek((page - 1) * page_size)
        handle.write(bytes(page_size))


def json_dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


# ----------------------------------------------------------------------
# JSON and mozlz4
# ----------------------------------------------------------------------


def mozlz4(document: object | bytes) -> bytes:
    """A ``mozLz40\\0`` file: the magic, the expanded size and an LZ4 block that is one run of literals."""
    raw = document if isinstance(document, bytes) else json.dumps(document).encode("utf-8")
    length = len(raw)
    token = bytearray([min(length, 15) << 4])
    if length >= 15:  # noqa: PLR2004 -- the LZ4 literal-length nibble
        remaining = length - 15
        while remaining >= 255:  # noqa: PLR2004
            token.append(255)
            remaining -= 255
        token.append(remaining)
    return b"mozLz40\x00" + length.to_bytes(4, "little") + bytes(token) + raw


def chromium_bookmarks(path: Path) -> Path:
    """A ``Bookmarks`` file: nested folders, a node with ``meta_info`` and one without, and a key the catalog does not know."""
    leaf = {
        "date_added": str(WEBKIT_TRAP),
        "date_last_used": "0",
        "guid": "g-a",
        "id": "5",
        "name": "A",
        "type": "url",
        "url": "https://example.test/a",
    }
    document = {
        "checksum": "00",
        "roots": {
            "bookmark_bar": {
                "children": [
                    {**leaf, "meta_info": {"power_bookmark_meta": ""}, "show_icon": False},
                    {
                        "children": [
                            {
                                "date_added": str(WEBKIT_TRAP + 1),
                                "guid": "g-b",
                                "id": "7",
                                "name": "B",
                                "type": "url",
                                "url": "https://example.test/b",
                            }
                        ],
                        "date_added": str(WEBKIT_TRAP),
                        "date_modified": str(WEBKIT_TRAP + 2),
                        "guid": "g-f",
                        "id": "6",
                        "name": "Folder",
                        "type": "folder",
                    },
                ],
                "date_added": str(WEBKIT_TRAP),
                "id": "1",
                "name": "Bar",
                "type": "folder",
            },
            "other": {"children": [], "date_added": "0", "id": "2", "name": "Other", "type": "folder"},
            "synced": {"children": [], "date_added": "0", "id": "3", "name": "Mobile", "type": "folder"},
            "sync_transaction_version": "1",
        },
        "version": 1,
    }
    return write_text(path, json_dump(document))


def chromium_extensions_preferences(profile: Path) -> None:
    """``Secure Preferences`` and ``Preferences`` with extensions that carry a manifest, read one from ``Extensions/``, or have none."""
    settings = {
        "aaaa": {
            "manifest": {"name": "Ext A", "version": "1.0", "description": "first", "icons": {"16": "a.png"}},
            "location": 1,
            "state": 1,
            "path": "aaaa/1.0",
            "from_webstore": True,
            "first_install_time": str(WEBKIT_TRAP),
            "last_update_time": "0",
            "active_permissions": {"api": ["tabs"]},
            "granted_permissions": {"api": ["tabs", "storage"]},
            "disable_reasons": [1],
            "unknown_key": {"x": 1},
        },
        "bbbb": {"location": 4, "path": "bbbb/2.0", "state": 0},
        "cccc": {"location": 4, "path": "cccc/3.0"},
        "dddd": {"path": "C:\\Users\\someone\\ext"},
        "eeee": {"path": "../eeee/1.0"},
        "ffff": {"path": "ffff/1.0"},
        # The shape of Chrome 2018: the time it was installed is install_time, and there is no first_install_time.
        "gggg": {"manifest": {"name": "Ext G", "version": "0.1"}, "install_time": str(WEBKIT_TRAP + 7), "location": 1},
    }
    write_text(profile / "Secure Preferences", json_dump({"extensions": {"settings": settings}}))
    write_text(profile / "Preferences", json_dump({"extensions": {"settings": {"aaaa": {"state": 0, "location": 1}}}}))
    write_text(profile / "Extensions" / "bbbb" / "2.0" / "manifest.json", json_dump({"name": "Ext B", "version": "2.0", "description": "from file"}))


def chromium_local_state(path: Path) -> Path:
    """A ``Local State`` with two profiles; ``Profile 1`` is the last used and has a fractional ``active_time``."""
    document = {
        "os_crypt": {"encrypted_key": "ZmFrZQ=="},
        "profile": {
            "info_cache": {
                "Default": {"name": "Person 1", "user_name": "", "is_using_default_name": True, "active_time": 1700000000, "avatar_icon": "x"},
                "Profile 1": {
                    "name": "Work",
                    "user_name": "user@example.test",
                    "gaia_name": "G",
                    "active_time": 1718829478.123,
                    "is_ephemeral": False,
                },
            },
            "last_used": "Profile 1",
        },
    }
    return write_text(path, json_dump(document))


def firefox_extensions_json(path: Path) -> Path:
    addon = {
        "id": "ext@example.test",
        "syncGUID": "{g}",
        "version": "1.2",
        "type": "extension",
        "visible": True,
        "active": True,
        "userDisabled": False,
        "installDate": 1700000000123,
        "updateDate": 0,
        "location": "app-profile",
        "signedState": 2,
        "defaultLocale": {"name": "Ext", "description": "d", "creator": "c", "homepageURL": "https://example.test/"},
        "iconURL": None,
    }
    return write_text(
        path, json_dump({"schemaVersion": 33, "addons": [addon, {"id": "theme@example.test", "type": "theme", "installDate": 1700000001000}]})
    )


def firefox_logins_json(path: Path) -> Path:
    login = {
        "id": 1,
        "hostname": "https://example.test",
        "httpRealm": None,
        "formSubmitURL": "https://example.test",
        "usernameField": "u",
        "passwordField": "p",
        "encryptedUsername": "QUJD",
        "encryptedPassword": "REVG",
        "guid": "{l}",
        "encType": 1,
        "timeCreated": 1700000000123,
        "timeLastUsed": 1700000001123,
        "timePasswordChanged": 1700000002123,
        "timesUsed": 3,
        "syncCounter": 0,
    }
    return write_text(path, json_dump({"nextId": 2, "logins": [login], "disabledHosts": ["https://never.test"], "version": 3}))


def _entries(count: int, label: str) -> list[dict[str, str]]:
    return [{"url": f"https://example.test/{label}{number}", "title": f"{label} {number}", "ID": number} for number in range(1, count + 1)]


def firefox_session(path: Path) -> Path:
    """A session with an open window of two tabs and a closed tab (three entries), and a closed window with one tab."""
    document = {
        "version": ["sessionrestore", 1],
        "session": {"startTime": 1, "lastUpdate": 2},
        "windows": [
            {
                "tabs": [
                    {"entries": _entries(3, "open"), "index": 2, "lastAccessed": 1700000000123, "hidden": False, "userContextId": 0, "image": "x"},
                    {"entries": _entries(1, "pinned"), "index": 1, "pinned": True, "lastAccessed": 0},
                ],
                "_closedTabs": [
                    {
                        "state": {"entries": _entries(3, "gone"), "index": 3, "lastAccessed": 1700000002000},
                        "title": "gone",
                        "closedAt": 1700000003000,
                    },
                ],
            }
        ],
        "_closedWindows": [{"tabs": [{"entries": _entries(2, "win"), "index": 9, "lastAccessed": 1700000004000}], "closedAt": 1700000005000}],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(mozlz4(document))
    return path
