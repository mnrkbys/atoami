# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic ``Shortcuts``, ``Top Sites``, ``Favicons`` and ``favicons.sqlite`` files for BRW-034 (docs/design/14-quality-and-ops.md 14.27).

Every URL and value is made up here; the tables carry the columns of the versions the tests name.
"""

from __future__ import annotations

from contextlib import closing
from typing import TYPE_CHECKING

from tests.fixtures.browser.synthetic import WEBKIT_TRAP, connect

if TYPE_CHECKING:
    from pathlib import Path

#: The time of the second kind of bitmap, a second after ``WEBKIT_TRAP``.
LATER = WEBKIT_TRAP + 1_000_000
PNG = bytes.fromhex("89504e470d0a1a0a")


def _meta(db: object, version: int) -> None:
    db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")  # type: ignore[attr-defined]
    db.execute("INSERT INTO meta VALUES ('version', ?)", (str(version),))  # type: ignore[attr-defined]


def chromium_shortcuts(path: Path, *, version: int = 2) -> Path:
    """A ``Shortcuts`` database: version 2 has ``document_type``, version 1 does not."""
    with closing(connect(path)) as db:
        _meta(db, version)
        db.execute(
            "CREATE TABLE omni_box_shortcuts (id VARCHAR PRIMARY KEY, text VARCHAR, fill_into_edit VARCHAR, url VARCHAR, contents VARCHAR,"
            " contents_class VARCHAR, description VARCHAR, description_class VARCHAR, transition INTEGER, type INTEGER, keyword VARCHAR,"
            " last_access_time INTEGER, number_of_hits INTEGER" + (", document_type INTEGER" if version >= 2 else "") + ")"
        )
        tail = ", 0" if version >= 2 else ""
        db.execute(
            f"INSERT INTO omni_box_shortcuts VALUES ('guid-1', 'exa', 'https://example.test/a', 'https://example.test/a', 'example.test/a', '0,3', 'Page A', '0,0', 1, 0, '', ?, 3{tail})",
            (WEBKIT_TRAP,),
        )
        db.execute(
            f"INSERT INTO omni_box_shortcuts VALUES ('guid-2', 'q', 'q made up', 'https://search.test/?q=made+up', 'made up', '', '', '', 8, 9, 'search.test', 0, 1{tail})"
        )
        db.commit()
    return path


def chromium_top_sites(path: Path, *, version: int = 5) -> Path:
    """A ``Top Sites`` database: version 5 has ``top_sites``, version 3 has only ``thumbnails``."""
    with closing(connect(path)) as db:
        _meta(db, version)
        if version >= 4:  # noqa: PLR2004 -- the first version with top_sites
            db.execute("CREATE TABLE top_sites (url LONGVARCHAR PRIMARY KEY, url_rank INTEGER, title LONGVARCHAR)")
            db.execute("INSERT INTO top_sites VALUES ('https://example.test/top-b', 1, 'Top B')")
            db.execute("INSERT INTO top_sites VALUES ('https://example.test/top-a', 0, 'Top A')")
        else:
            db.execute("CREATE TABLE thumbnails (url LONGVARCHAR PRIMARY KEY, url_rank INTEGER, title LONGVARCHAR, thumbnail BLOB)")
            db.execute("INSERT INTO thumbnails VALUES ('https://example.test/old', 0, 'Old', x'00')")
        db.commit()
    return path


def chromium_favicons(path: Path, *, version: int = 9) -> Path:
    """A ``Favicons`` database.

    Icon 1 was fetched on a visit and has two sizes (``last_updated`` set, ``last_requested`` 0). Icon 2 was fetched on demand
    (``last_updated`` 0). Icon 3 is an ``ON_VISIT`` icon that was expired (both 0). Page ``missing`` maps to an icon the
    ``favicons`` table does not have, and page ``unmapped`` to none.
    """
    with closing(connect(path)) as db:
        _meta(db, version)
        db.execute("CREATE TABLE favicons (id INTEGER PRIMARY KEY, url LONGVARCHAR NOT NULL, icon_type INTEGER DEFAULT 1)")
        db.execute(
            "CREATE TABLE icon_mapping (id INTEGER PRIMARY KEY, page_url LONGVARCHAR NOT NULL, icon_id INTEGER"
            + (", page_url_type INTEGER DEFAULT 0" if version >= 9 else "")  # noqa: PLR2004 -- the version that added it
            + ")"
        )
        db.execute(
            "CREATE TABLE favicon_bitmaps (id INTEGER PRIMARY KEY, icon_id INTEGER NOT NULL, last_updated INTEGER DEFAULT 0, image_data BLOB,"
            " width INTEGER DEFAULT 0, height INTEGER DEFAULT 0, last_requested INTEGER DEFAULT 0)"
        )
        db.execute("INSERT INTO favicons VALUES (1, 'https://cdn.test/a.ico', 1), (2, 'https://cdn.test/b.png', 2), (3, 'https://cdn.test/c.png', 2)")
        extra = ", 0" if version >= 9 else ""  # noqa: PLR2004
        for number, (page, icon) in enumerate(
            (("https://example.test/a", 1), ("https://example.test/a2", 1), ("https://example.test/b", 2), ("https://example.test/missing", 99)), 1
        ):
            db.execute(f"INSERT INTO icon_mapping VALUES (?, ?, ?{extra})", (number, page, icon))
        db.execute(f"INSERT INTO icon_mapping VALUES (5, 'https://example.test/unmapped', NULL{extra})")
        db.execute("INSERT INTO favicon_bitmaps VALUES (1, 1, ?, ?, 16, 16, 0)", (WEBKIT_TRAP, PNG))
        db.execute("INSERT INTO favicon_bitmaps VALUES (2, 1, ?, ?, 32, 32, 0)", (WEBKIT_TRAP, PNG + b"\x01"))
        db.execute("INSERT INTO favicon_bitmaps VALUES (3, 2, 0, ?, 16, 16, ?)", (PNG, LATER))
        db.execute("INSERT INTO favicon_bitmaps VALUES (4, 3, 0, ?, 16, 16, 0)", (PNG,))
        db.commit()
    return path


def firefox_favicons(path: Path, *, current: bool = True) -> Path:
    """A ``favicons.sqlite``; an old one lacks ``moz_icons.flags`` and ``moz_icons_to_pages.expire_ms``.

    The pairs are inserted out of primary key order.
    """
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE moz_icons (id INTEGER PRIMARY KEY, icon_url TEXT NOT NULL, fixed_icon_url_hash INTEGER NOT NULL, width INTEGER NOT NULL DEFAULT 0,"
            " root INTEGER NOT NULL DEFAULT 0, color INTEGER, expire_ms INTEGER NOT NULL DEFAULT 0, data BLOB"
            + (", flags INTEGER" if current else "")
            + ")"
        )
        db.execute("CREATE TABLE moz_pages_w_icons (id INTEGER PRIMARY KEY, page_url TEXT NOT NULL, page_url_hash INTEGER NOT NULL)")
        db.execute(
            "CREATE TABLE moz_icons_to_pages (page_id INTEGER NOT NULL, icon_id INTEGER NOT NULL"
            + (", expire_ms INTEGER NOT NULL DEFAULT 0" if current else "")
            + ", PRIMARY KEY (page_id, icon_id)) WITHOUT ROWID"
        )
        flags = ", 1" if current else ""
        db.execute(f"INSERT INTO moz_icons VALUES (1, 'https://cdn.test/f.ico', 11, 16, 0, NULL, 1700000000123, ?{flags})", (PNG,))
        db.execute(f"INSERT INTO moz_icons VALUES (2, 'https://cdn.test/f.svg', 12, 65535, 1, 5, 0, NULL{flags})")
        db.execute("INSERT INTO moz_pages_w_icons VALUES (1, 'https://example.test/ff-a', 21), (2, 'https://example.test/ff-b', 22)")
        for page, icon in ((2, 1), (1, 2), (1, 1)):
            if current:
                db.execute("INSERT INTO moz_icons_to_pages VALUES (?, ?, ?)", (page, icon, 1700000000000 + page))
            else:
                db.execute("INSERT INTO moz_icons_to_pages VALUES (?, ?)", (page, icon))
        db.execute("PRAGMA user_version = 0")
        db.commit()
    return path
