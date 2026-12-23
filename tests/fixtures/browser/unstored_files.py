# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001 -- a module of the test fixtures, not part of a package
"""Synthetic ``Network Action Predictor``, ``DIPS``, ``Web Data``, ``permissions.sqlite`` and ``webappsstore.sqlite`` files for BRW-055.

Every origin and value is made up here; the tables carry the columns of the versions the tests name
(docs/design/14-quality-and-ops.md 14.27, ADR-0122).
"""

from __future__ import annotations

from contextlib import closing
from typing import TYPE_CHECKING

from tests.fixtures.browser.synthetic import PRTIME_SAMPLE as PRTIME
from tests.fixtures.browser.synthetic import WEBKIT_TRAP, connect

if TYPE_CHECKING:
    from pathlib import Path

#: ``WEBKIT_TRAP`` (2024-06-19T20:43:11.354559Z) as Unix seconds, and a second later as WebKit microseconds.
UNIX_SECONDS = 1718829791
LATER = WEBKIT_TRAP + 1_000_000


def _meta(db: object, version: int) -> None:
    db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")  # type: ignore[attr-defined]
    db.execute("INSERT INTO meta VALUES ('version', ?)", (str(version),))  # type: ignore[attr-defined]


def network_action_predictor(path: Path) -> Path:
    """A ``Network Action Predictor`` database, which has no ``meta`` table."""
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE network_action_predictor (id VARCHAR(36) PRIMARY KEY, user_text VARCHAR, url VARCHAR, number_of_hits INTEGER, number_of_misses INTEGER)"
        )
        db.execute("INSERT INTO network_action_predictor VALUES ('g-1', 'ex', 'https://example.test/', 2, 1)")
        db.execute("INSERT INTO network_action_predictor VALUES ('g-2', 'exa', 'https://example.test/a', 1, 0)")
        db.commit()
    return path


def dips(path: Path, *, version: int = 11) -> Path:
    """A ``DIPS`` database: version 1 has the stateless and user interaction names, version 11 the bounce and user activation names."""
    with closing(connect(path)) as db:
        _meta(db, version)
        if version == 1:
            db.execute(
                "CREATE TABLE bounces (site TEXT PRIMARY KEY, first_site_storage_time INTEGER, last_site_storage_time INTEGER,"
                " first_user_interaction_time INTEGER, last_user_interaction_time INTEGER, first_stateful_bounce_time INTEGER,"
                " last_stateful_bounce_time INTEGER, first_stateless_bounce_time INTEGER, last_stateless_bounce_time INTEGER)"
            )
            db.execute("INSERT INTO bounces VALUES ('example.test', ?, 0, ?, ?, 0, 0, ?, ?)", (WEBKIT_TRAP, WEBKIT_TRAP, LATER, WEBKIT_TRAP, LATER))
        else:
            db.execute(
                "CREATE TABLE bounces (site TEXT PRIMARY KEY, first_user_activation_time INTEGER, last_user_activation_time INTEGER,"
                " first_bounce_time INTEGER, last_bounce_time INTEGER, first_web_authn_assertion_time INTEGER, last_web_authn_assertion_time INTEGER)"
            )
            db.execute("INSERT INTO bounces VALUES ('example.test', ?, ?, ?, ?, 0, 0)", (WEBKIT_TRAP, LATER, WEBKIT_TRAP, LATER))
            db.execute("INSERT INTO bounces VALUES ('quiet.test', 0, 0, 0, 0, 0, 0)")
            db.execute(
                "CREATE TABLE popups (opener_site TEXT NOT NULL, popup_site TEXT NOT NULL, access_id INTEGER, last_popup_time INTEGER,"
                " is_current_interaction BOOLEAN, is_authentication_interaction BOOLEAN)"
            )
            db.execute("INSERT INTO popups VALUES ('example.test', 'login.test', 7, ?, 1, 1)", (WEBKIT_TRAP,))
        db.commit()
    return path


#: The columns of ``keywords`` that only the older files have (an Administrator's ``Web Data`` of version 77 in the 2018 sample).
LEGACY_KEYWORD_COLUMNS = ", show_in_default_list INTEGER, instant_url VARCHAR, search_terms_replacement_key VARCHAR, instant_url_post_params VARCHAR"
LEGACY_KEYWORD_VALUES = ", 1, 'https://instant.test/', 'rk', 'ip'"


def keywords(path: Path, *, version: int | None = 158) -> Path:
    """A ``Web Data`` database with ``keywords``: version 76 and earlier keep Unix seconds and have no ``url_hash``; ``None`` has no ``meta``."""
    seconds = version is not None and version < 77
    legacy = version is not None and version <= 77  # noqa: PLR2004 -- the files of this age still have the instant columns  # noqa: PLR2004 -- the version that moved the times to WebKit microseconds
    created, modified = (UNIX_SECONDS, UNIX_SECONDS + 1) if seconds else (WEBKIT_TRAP, LATER)
    with closing(connect(path)) as db:
        if version is not None:
            _meta(db, version)
        db.execute(
            "CREATE TABLE keywords (id INTEGER PRIMARY KEY, short_name VARCHAR NOT NULL, keyword VARCHAR NOT NULL, favicon_url VARCHAR NOT NULL,"
            " url VARCHAR NOT NULL, safe_for_autoreplace INTEGER, originating_url VARCHAR, date_created INTEGER DEFAULT 0, usage_count INTEGER DEFAULT 0,"
            " input_encodings VARCHAR, suggest_url VARCHAR, prepopulate_id INTEGER DEFAULT 0, created_by_policy INTEGER DEFAULT 0,"
            " last_modified INTEGER DEFAULT 0, sync_guid VARCHAR, alternate_urls VARCHAR, image_url VARCHAR, search_url_post_params VARCHAR,"
            " suggest_url_post_params VARCHAR, image_url_post_params VARCHAR, new_tab_url VARCHAR, last_visited INTEGER DEFAULT 0"
            + (", is_active INTEGER DEFAULT 0, url_hash BLOB" if not seconds else "")
            + (LEGACY_KEYWORD_COLUMNS if legacy else "")
            + ")"
        )
        tail = (", 1, x'0a0b'" if not seconds else "") + (LEGACY_KEYWORD_VALUES if legacy else "")
        db.execute(
            "INSERT INTO keywords VALUES (2, 'Example', 'example.test', '', 'https://example.test/?q={searchTerms}', 1, '', ?, 4, 'UTF-8', '', 0, 0, ?,"
            f" 'sync-1', '[]', '', '', '', '', '', ?{tail})",
            (created, modified, modified),
        )
        db.execute(
            "INSERT INTO keywords VALUES (3, 'Builtin', 'builtin.test', '', 'https://builtin.test/?q={searchTerms}', 1, '', 0, 0, 'UTF-8', '', 1, 0, 0,"
            f" 'sync-2', '[]', '', '', '', '', '', 0{tail})"
        )
        db.commit()
    return path


def addresses(path: Path, *, version: int = 158) -> Path:
    """A ``Web Data`` database with the version 134 layout; a version below 134 has no ``addresses`` table."""
    with closing(connect(path)) as db:
        _meta(db, version)
        if version >= 134:  # noqa: PLR2004 -- the first version with addresses
            db.execute(
                "CREATE TABLE addresses (guid VARCHAR PRIMARY KEY, use_count INTEGER, use_date INTEGER, date_modified INTEGER, use_date2 INTEGER,"
                " use_date3 INTEGER, language_code VARCHAR, label VARCHAR, initial_creator_id INTEGER, last_modifier_id INTEGER, record_type INTEGER)"
            )
            db.execute(
                "CREATE TABLE address_type_tokens (guid VARCHAR, type INTEGER, value VARCHAR, verification_status INTEGER, observations BLOB,"
                " PRIMARY KEY (guid, type))"
            )
            db.execute(
                "INSERT INTO addresses VALUES ('addr-1', 3, ?, ?, ?, 0, 'en', '', 70000, 70000, 0)",
                (UNIX_SECONDS, UNIX_SECONDS - 60, UNIX_SECONDS - 5),
            )
            db.execute("INSERT INTO address_type_tokens VALUES ('addr-1', 7, 'Alice Example', 1, x'0102')")
            db.execute("INSERT INTO address_type_tokens VALUES ('addr-1', 33, '1 Example Street', 2, NULL)")
        db.commit()
    return path


def bare_web_data(path: Path, *, version: int) -> Path:
    """A ``Web Data`` of ``version`` whose only table is ``meta``: it has no address table of any layout."""
    with closing(connect(path)) as db:
        _meta(db, version)
        db.commit()
    return path


_ADDRESS_COLUMNS = (
    "guid VARCHAR PRIMARY KEY, use_count INTEGER, use_date INTEGER, date_modified INTEGER, language_code VARCHAR, label VARCHAR,"
    " initial_creator_id INTEGER, last_modifier_id INTEGER"
)
_TYPE_COLUMNS = "guid VARCHAR, type INTEGER, value VARCHAR, verification_status INTEGER, PRIMARY KEY (guid, type)"


def separate_address_stores(path: Path, *, version: int = 120, edge: bool = False) -> Path:
    """A ``Web Data`` of versions 107 to 133: ``contact_info`` and ``local_addresses`` (no ``record_type``) with their token tables.

    Both tables hold one address each, so their ``rowid`` is 1 in each. ``edge`` adds ``edge_server_addresses`` with one row.
    """
    with closing(connect(path)) as db:
        _meta(db, version)
        for table, guid, street in (("contact_info", "account-1", "1 Account Road"), ("local_addresses", "device-1", "2 Device Road")):
            db.execute(f"CREATE TABLE {table} ({_ADDRESS_COLUMNS})")
            db.execute(f"CREATE TABLE {table}_type_tokens ({_TYPE_COLUMNS})")
            db.execute(f"INSERT INTO {table} VALUES (?, 2, ?, ?, 'en', '', 70000, 70000)", (guid, UNIX_SECONDS, UNIX_SECONDS - 60))
            db.execute(f"INSERT INTO {table}_type_tokens VALUES (?, 33, ?, 2)", (guid, street))
        if edge:
            db.execute(f"CREATE TABLE edge_server_addresses ({_ADDRESS_COLUMNS})")
            db.execute(f"CREATE TABLE edge_server_addresses_type_tokens ({_TYPE_COLUMNS})")
            db.execute("INSERT INTO edge_server_addresses VALUES ('edge-1', 1, ?, 0, 'ja', '', 1, 1)", (UNIX_SECONDS,))
            db.execute("INSERT INTO edge_server_addresses_type_tokens VALUES ('edge-1', 33, '3 Edge Road', 0)")
        db.commit()
    return path


def old_address_profiles(
    path: Path,
    *,
    version: int = 98,
    side_tables: tuple[str, ...] = ("names", "emails", "phones", "addresses", "birthdates", "trash"),
    rows: bool = True,
) -> Path:
    """A ``Web Data`` of version 112 or earlier: ``autofill_profiles`` with the side tables named in ``side_tables``.

    Alice (``p-1``) has two e-mail addresses and two phone numbers and is not in the trash; Bob (``p-2``) is in the trash. ``orphan-trash``
    is only in the trash and ``orphan-mail`` only in the e-mail table. ``rows=False`` leaves every table empty, as version 113 does.
    """
    with closing(connect(path)) as db:
        _meta(db, version)
        db.execute(
            "CREATE TABLE autofill_profiles (guid VARCHAR PRIMARY KEY, company_name VARCHAR, street_address VARCHAR, dependent_locality VARCHAR,"
            " city VARCHAR, state VARCHAR, zipcode VARCHAR, sorting_code VARCHAR, country_code VARCHAR, date_modified INTEGER NOT NULL DEFAULT 0,"
            " origin VARCHAR DEFAULT '', language_code VARCHAR, use_count INTEGER NOT NULL DEFAULT 0, use_date INTEGER NOT NULL DEFAULT 0,"
            " validity_bitfield UNSIGNED NOT NULL DEFAULT 0, is_client_validity_states_updated INTEGER NOT NULL DEFAULT 0)"
        )
        tables = {
            "names": "autofill_profile_names (guid VARCHAR, first_name VARCHAR, middle_name VARCHAR, last_name VARCHAR, full_name VARCHAR)",
            "emails": "autofill_profile_emails (guid VARCHAR, email VARCHAR)",
            "phones": "autofill_profile_phones (guid VARCHAR, number VARCHAR)",
            "addresses": "autofill_profile_addresses (guid VARCHAR, street_address VARCHAR, street_address_status INTEGER, city VARCHAR)",
            "birthdates": "autofill_profile_birthdates (guid VARCHAR, day INTEGER, month INTEGER, year INTEGER)",
            "trash": "autofill_profiles_trash (guid VARCHAR)",
        }
        for name in side_tables:
            db.execute(f"CREATE TABLE {tables[name]}")
        if rows:
            db.execute(
                "INSERT INTO autofill_profiles VALUES ('p-1', 'Acme', '1 Old Road', '', 'Oldtown', 'CA', '90001', '', 'US', ?, 'https://example.test/form', 'en', 3, ?, 0, 1)",
                (UNIX_SECONDS - 60, UNIX_SECONDS),
            )
            db.execute(
                "INSERT INTO autofill_profiles VALUES ('p-2', '', '2 Old Road', '', 'Newtown', '', '', '', 'JP', 0, 'Chrome settings', 'ja', 0, 0, 0, 0)"
            )
            inserts = {
                "names": ["('p-1', 'Alice', '', 'Example', 'Alice Example')", "('p-2', 'Bob', '', 'Example', 'Bob Example')"],
                "emails": ["('p-1', 'alice@example.test')", "('p-1', 'alice2@example.test')", "('orphan-mail', 'ghost@example.test')"],
                "phones": ["('p-1', '+15550100')", "('p-1', '+15550101')"],
                "addresses": ["('p-1', '1 Old Road', 2, 'Oldtown')"],
                "birthdates": ["('p-1', 1, 2, 1990)"],
                "trash": ["('p-2')", "('orphan-trash')"],
            }
            for name in side_tables:
                table = tables[name].split(" ", 1)[0]
                for values in inserts[name]:
                    db.execute(f"INSERT INTO {table} VALUES {values}")
        db.commit()
    return path


def server_addresses(path: Path, *, version: int = 120, metadata: bool = True) -> Path:
    """A ``Web Data`` of version 120 or earlier with Google Payments addresses; the second has no metadata row.

    ``use_date`` of the metadata is WebKit microseconds, unlike the seconds of every other address time.
    """
    with closing(connect(path)) as db:
        _meta(db, version)
        db.execute(
            "CREATE TABLE server_addresses (id VARCHAR PRIMARY KEY, company_name VARCHAR, street_address VARCHAR, address_1 VARCHAR,"
            " address_2 VARCHAR, address_3 VARCHAR, address_4 VARCHAR, postal_code VARCHAR, sorting_code VARCHAR, country_code VARCHAR,"
            " language_code VARCHAR, recipient_name VARCHAR, phone_number VARCHAR)"
        )
        db.execute(
            "INSERT INTO server_addresses VALUES ('p-1', 'Acme', '1 Pay Street', 'CA', 'Pay City', '', '', '90001', '', 'US', 'en', 'Alice Example', '+15550100')"
        )
        db.execute("INSERT INTO server_addresses VALUES ('p-2', '', '2 Pay Street', '', '', '', '', '', '', 'JP', 'ja', 'Bob Example', '')")
        if metadata:
            db.execute(
                "CREATE TABLE server_address_metadata (id VARCHAR PRIMARY KEY, use_count INTEGER NOT NULL DEFAULT 0, use_date INTEGER NOT NULL DEFAULT 0, has_converted BOOL NOT NULL DEFAULT FALSE)"
            )
            db.execute("INSERT INTO server_address_metadata VALUES ('p-1', 4, ?, 1)", (WEBKIT_TRAP,))
        db.commit()
    return path


def permissions(path: Path, *, version: int = 13) -> Path:
    """A ``permissions.sqlite``: version 13 has ``moz_origin_interactions``, version 9 does not; ``moz_hosts`` stays in both."""
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE moz_perms (id INTEGER PRIMARY KEY, origin TEXT, type TEXT, permission INTEGER, expireType INTEGER, expireTime INTEGER,"
            " modificationTime INTEGER)"
        )
        db.execute(
            "CREATE TABLE moz_hosts (id INTEGER PRIMARY KEY, host TEXT, type TEXT, permission INTEGER, expireType INTEGER, expireTime INTEGER, modificationTime INTEGER)"
        )
        db.execute("INSERT INTO moz_perms VALUES (1, 'https://example.test', 'desktop-notification', 1, 0, 0, 1700000000123)")
        db.execute("INSERT INTO moz_perms VALUES (2, 'https://login.test', 'login-saving', 2, 1, 1700000100000, 1700000000456)")
        db.execute("INSERT INTO moz_hosts VALUES (1, 'old.test', 'cookie', 1, 0, 0, 1700000000000)")
        if version >= 13:  # noqa: PLR2004 -- the first version with moz_origin_interactions
            db.execute("CREATE TABLE moz_origin_interactions (origin TEXT PRIMARY KEY, lastInteractionTime INTEGER)")
            db.execute("INSERT INTO moz_origin_interactions VALUES ('https://example.test', 1700000000789)")
            db.execute("INSERT INTO moz_origin_interactions VALUES ('https://example.test^userContextId=1', 0)")
        db.execute(f"PRAGMA user_version = {version}")
        db.commit()
    return path


def webappsstore(path: Path) -> Path:
    """A ``webappsstore.sqlite`` or ``storage/ls-archive.sqlite`` with ``webappsstore2``."""
    with closing(connect(path)) as db:
        db.execute("CREATE TABLE webappsstore2 (originAttributes TEXT, originKey TEXT, scope TEXT, key TEXT, value TEXT)")
        db.execute(f"INSERT INTO webappsstore2 VALUES ('', 'moc.elpmaxe.:https:443', NULL, 'theme-{path.stem}', 'dark')")
        db.commit()
    return path


def snappy_literal(data: bytes) -> bytes:
    """``data`` as a Snappy block of one literal, which any Snappy reader expands (the preamble is the length)."""
    assert len(data) < 60  # noqa: PLR2004,S101 -- a literal of up to 60 bytes has its length in the tag
    return bytes([len(data)]) + bytes([(len(data) - 1) << 2]) + data


def local_storage(path: Path, rows: list[tuple[str, int, int, int, bytes]], *, origin: str | None = "https://example.test") -> Path:
    """An LSNG ``data.sqlite``: ``rows`` are ``(key, utf16_length, conversion_type, compression_type, value)``; ``origin=None`` leaves ``database`` empty."""
    with closing(connect(path)) as db:
        db.execute(
            "CREATE TABLE database (origin TEXT NOT NULL, usage INTEGER NOT NULL DEFAULT 0, last_vacuum_time INTEGER NOT NULL DEFAULT 0,"
            " last_analyze_time INTEGER NOT NULL DEFAULT 0, last_vacuum_size INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE data (key TEXT PRIMARY KEY, utf16_length INTEGER NOT NULL, conversion_type INTEGER NOT NULL,"
            " compression_type INTEGER NOT NULL, last_access_time INTEGER NOT NULL DEFAULT 0, value BLOB NOT NULL)"
        )
        if origin is not None:
            db.execute("INSERT INTO database VALUES (?, 120, ?, 0, 4096)", (origin, PRTIME))
        for key, length, conversion, compression, value in rows:
            db.execute("INSERT INTO data VALUES (?, ?, ?, ?, 0, ?)", (key, length, conversion, compression, value))
        db.execute("PRAGMA user_version = 80")
        db.commit()
    return path


def edge_extended_addresses(path: Path, *, version: int = 138) -> Path:
    """An Edge ``Web Data`` with ``autofill_profile_edge_extended``; the second row has only a year and the third nothing but the guid."""
    with closing(connect(path)) as db:
        _meta(db, version)
        db.execute(
            "CREATE TABLE autofill_profile_edge_extended (guid VARCHAR PRIMARY KEY, date_of_birth_day VARCHAR, date_of_birth_month VARCHAR,"
            " date_of_birth_year VARCHAR, source INTEGER NOT NULL DEFAULT 0, source_id VARCHAR, digital_id_category INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute("INSERT INTO autofill_profile_edge_extended VALUES ('e-1', '07', '03', '1990', 2, 'src-1', 1)")
        db.execute("INSERT INTO autofill_profile_edge_extended VALUES ('e-2', '', '', '1985', 0, NULL, 0)")
        db.execute("INSERT INTO autofill_profile_edge_extended (guid) VALUES ('e-3')")
        db.commit()
    return path
