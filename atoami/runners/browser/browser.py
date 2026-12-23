# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Browser runners that read the SQLite, JSON and SNSS files of a ``browser_dir`` in-process.

One runner serves every browser capability: the catalog (``catalog.yaml``) declares the files, tables and columns
(docs/design/10-normalized-schema.md 10.11, ADR-0093). No external tool is started and no raw output is written: the
files are the input itself, so the same information stays reachable without it
(docs/design/08-runner-contract.md「外部プロセスを持たないRunnerのraw出力規約」).
"""

from __future__ import annotations

import functools
import json
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.core.operation_control import raise_if_canceled
from atoami.runners.base import BaseRunner, ChildTableRunner, RunContext
from atoami.runners.browser import search_engines
from atoami.runners.browser.autofill_profiles import LAYOUT_TABLES, Sides, orphan_rows
from atoami.runners.browser.cache import cache_rows
from atoami.runners.browser.cache_storage import cache_storage_rows
from atoami.runners.browser.catalog import BrowserCapability, Column, load_catalog, numeric_version
from atoami.runners.browser.code_cache import code_cache_rows
from atoami.runners.browser.convert import SqliteText, sqlite_mismatch, sqlite_value
from atoami.runners.browser.decrypt import (
    BOOKMARK_CAPABILITIES,
    DECRYPTED_COLUMNS,
    HOST_BOUND_COOKIE_VERSION,
    SESSION_CAPABILITIES,
    ChromiumDecryptor,
    FirefoxDecryptor,
    note_failure,
)
from atoami.runners.browser.dom_storage import dom_storage_rows, split_storage_key
from atoami.runners.browser.extension_storage import extension_storage_rows
from atoami.runners.browser.file_system import file_system_entry_rows, file_system_origin_rows, present_in_artifact
from atoami.runners.browser.firefox_cache import firefox_cache_rows
from atoami.runners.browser.firefox_idb import firefox_idb_rows
from atoami.runners.browser.firefox_ls import firefox_ls_rows
from atoami.runners.browser.gcm_store import gcm_store_rows
from atoami.runners.browser.indexeddb import indexeddb_rows
from atoami.runners.browser.json_files import json_rows
from atoami.runners.browser.msiecf import index_dat_rows
from atoami.runners.browser.notifications import notification_rows
from atoami.runners.browser.profiles import CHROMIUM_LOCAL_CAPABILITIES, Profile, find_profiles
from atoami.runners.browser.rows import (
    W_DATABASE_UNREADABLE,
    W_TABLE_ABSENT,
    W_UNDECLARED_COLUMN,
    Fields,
    Read,
    Source,
    fill,
    fill_undeclared,
    shape,
)
from atoami.runners.browser.service_workers import service_worker_rows
from atoami.runners.browser.session_files import session_rows
from atoami.runners.browser.shared_proto_db import shared_proto_db_rows
from atoami.runners.browser.site_characteristics import site_characteristics_rows
from atoami.runners.browser.sync_data import sync_data_rows, sync_navigation_rows
from atoami.runners.browser.transport_security import candidate_name, cookie_host, host_hash, url_host
from atoami.runners.browser.webcache import webcache_rows
from atoami.runners.ese import Notes, shared_dir
from atoami.runners.tool_exec import require_input_path
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from atoami.core.browser_decryption import BrowserDecryption

#: The reader of each LevelDB capability that is not Local Storage or Session Storage (those share the default).
LEVELDB_READERS: dict[str, Callable[[Read], Iterator[dict[str, Any]]]] = {
    "chromium_indexeddb": indexeddb_rows,
    "chromium_extension_storage": extension_storage_rows,
    "chromium_service_workers": service_worker_rows,
    "chromium_notifications": notification_rows,
    "chromium_site_characteristics": site_characteristics_rows,
    "chromium_shared_proto_db": shared_proto_db_rows,
    "chromium_gcm_store": gcm_store_rows,
    "chromium_sync_data": sync_data_rows,
    "chromium_sync_navigations": sync_navigation_rows,
    "chromium_file_system_origins": file_system_origin_rows,
}
#: The reader of each capability whose files are simple-format cache directories.
SIMPLE_READERS: dict[str, Callable[[Read], Iterator[dict[str, Any]]]] = {
    "chromium_code_cache": code_cache_rows,
    "chromium_cache_storage": cache_storage_rows,
}
#: The reader of each format whose file or directory is read as it is, without a SQLite copy.
FILE_READERS: dict[str, Callable[[Read], Iterator[dict[str, Any]]]] = {
    "cache2": firefox_cache_rows,
    "blockfile": cache_rows,
    "msiecf": index_dat_rows,
}
TEMP_DIR_NAME = "_tmp"
SQLITE_SIDECARS = ("-wal", "-journal")
DOWNLOAD_CHAINS_TABLE = "downloads_url_chains"
FIREFOX_DESTINATION_ANNOTATION = "downloads/destinationFileURI"
FIREFOX_METADATA_ANNOTATION = "downloads/metaData"
FIREFOX_DOWNLOAD_TABLES = ("moz_annos", "moz_anno_attributes", "moz_places")
#: One row per destination annotation, with the same page's metaData annotation and the page (10.11「Firefoxのダウンロード」).
FIREFOX_DOWNLOADS_SQL = (
    "SELECT a.rowid, a.place_id, a.content, a.dateAdded, "
    "(SELECT m.content FROM moz_annos AS m JOIN moz_anno_attributes AS ma ON m.anno_attribute_id = ma.id "
    "WHERE m.place_id = a.place_id AND ma.name = ? ORDER BY m.id LIMIT 1), p.url, p.title "
    "FROM moz_annos AS a JOIN moz_anno_attributes AS at ON a.anno_attribute_id = at.id "
    "LEFT JOIN moz_places AS p ON p.id = a.place_id WHERE at.name = ?"
)


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _text(raw: object) -> str:
    return bytes(raw).decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)


# ----------------------------------------------------------------------
# SQLite (10.11「SQLiteのファイルの読み方」)
# ----------------------------------------------------------------------


def _copy_database(source: Source, directory: Path, notes: Notes) -> Path:
    """Copy the database with its ``-wal`` and ``-journal`` into ``directory``; the evidence is never opened.

    A sidecar that is a link out of the artifact is not copied: it would replay a file of the analysis host as evidence.
    """
    copy = directory / "database"
    shutil.copyfile(source.path, copy)
    for suffix in SQLITE_SIDECARS:
        sidecar = source.path.with_name(source.path.name + suffix)
        if not sidecar.exists() and not sidecar.is_symlink():
            continue
        if _inside(sidecar, source.artifact):
            shutil.copyfile(sidecar, directory / f"database{suffix}")
        else:
            notes.add(W_DATABASE_UNREADABLE, f"{source.path.name}{suffix} is not a file of the artifact and was not read", source.relative)
    return copy


def _tables(connection: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """The tables and views by lower-case name: the name as stored and its ``CREATE`` statement."""
    rows = connection.execute("SELECT name, sql FROM sqlite_master WHERE type IN ('table', 'view')").fetchall()
    return {_text(name).lower(): (_text(name), _text(sql or b"")) for name, sql in rows}


def _columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [_text(row[1]) for row in connection.execute(f"PRAGMA table_info({_quote(table)})")]


def _database_version(connection: sqlite3.Connection, engine: str) -> str | None:
    """The file's version: Chromium's ``meta`` row ``version``, Firefox's ``PRAGMA user_version``."""
    try:
        if engine == "firefox":
            return str(connection.execute("PRAGMA user_version").fetchone()[0])
        row = connection.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
    except sqlite3.DatabaseError:
        return None
    if row is None or row[0] is None:
        return None
    return _text(row[0]) if isinstance(row[0], bytes) else str(row[0])


@dataclass(slots=True)
class _Query:
    """The SELECT of a catalog table and which output column is which."""

    sql: str
    #: The declared columns in output order after the row id, and the undeclared columns after them.
    declared: list[Column]
    undeclared: list[str]
    rowid: bool
    #: The table's name for a row of a capability that reads several tables (``source_table``, ADR-0144); ``None`` otherwise.
    source_table: str | None = None
    #: Sets the columns of a row that the runner derives from other tables of the database (the side tables of an address).
    derive: Callable[[Fields], None] | None = None


def _build_query(connection: sqlite3.Connection, capability: BrowserCapability, tables: dict[str, tuple[str, str]], table: str) -> _Query:
    """The SELECT for the catalog table ``table`` with the capability's joins; ``table`` is any case, the database's own spelling is used."""
    table, create = tables[table.lower()]
    actual = _columns(connection, table)
    actual_lower = {name.lower(): name for name in actual}
    rowid = "WITHOUT ROWID" not in create.upper()
    select: list[str] = ["t.rowid"] if rowid else ["NULL"]
    declared: list[Column] = []
    own = [column for column in capability.columns if column.source and column.join is None]
    for column in own:
        if column.source.lower() in actual_lower:  # type: ignore[union-attr]
            select.append(f"t.{_quote(actual_lower[column.source.lower()])}")  # type: ignore[union-attr]
            declared.append(column)
    joins: list[str] = []
    for index, join in enumerate(capability.joins):
        joined = tables.get(join.table.lower())
        if joined is None:
            continue
        joined_actual = {name.lower(): name for name in _columns(connection, joined[0])}
        if join.local.lower() not in actual_lower or join.remote.lower() not in joined_actual:
            continue
        alias = f"j{index}"
        joins.append(
            f"LEFT JOIN {_quote(joined[0])} AS {alias} ON t.{_quote(actual_lower[join.local.lower()])} = {alias}.{_quote(joined_actual[join.remote.lower()])}"
        )
        for column in capability.columns:
            if column.join == join.table and column.source and column.source.lower() in joined_actual:
                select.append(f"{alias}.{_quote(joined_actual[column.source.lower()])}")
                declared.append(column)
    declared_sources = {column.source.lower() for column in own}  # type: ignore[union-attr]
    # A search capability reads the visits for their URLs only; the other columns of the visits are not its to report.
    undeclared = [] if capability.format == "url_search" else [name for name in actual if name.lower() not in declared_sources]
    select.extend(f"t.{_quote(name)}" for name in undeclared)
    sql = f"SELECT {', '.join(select)} FROM {_quote(table)} AS t {' '.join(joins)}"  # noqa: S608 -- every identifier goes through _quote
    if not rowid:
        # A WITHOUT ROWID row is numbered by its place in primary key order (10.11「共通カラム」).
        key = [_text(row[1]) for row in sorted(connection.execute(f"PRAGMA table_info({_quote(table)})"), key=lambda row: row[5]) if row[5]]
        sql += " ORDER BY " + ", ".join(f"t.{_quote(name)}" for name in key)
    return _Query(sql=sql, declared=declared, undeclared=undeclared, rowid=rowid, source_table=table if capability.has_source_table else None)


def _download_chains(
    connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], read: Read
) -> tuple[dict[int, list[bytes | None]], bool] | None:
    """The URLs of each download in chain order and whether the table was read to its end (10.11「Chromiumのダウンロード」).

    None when the database has no chain table. A table that cannot be read gives the chains read so far, which the rows then
    report as unknown (null) for the downloads it does not name rather than as empty.
    """
    if DOWNLOAD_CHAINS_TABLE not in tables:
        return None
    chains: dict[int, list[bytes | None]] = {}
    chain_table = _quote(tables[DOWNLOAD_CHAINS_TABLE][0])
    try:
        for download_id, url in connection.execute(f"SELECT id, url FROM {chain_table} ORDER BY id, chain_index"):  # noqa: S608 -- quoted
            chains.setdefault(download_id, []).append(url)
    except sqlite3.DatabaseError as error:
        read.notes.add(W_DATABASE_UNREADABLE, f"{error}; {DOWNLOAD_CHAINS_TABLE} was not read to its end", read.source.relative)
        return chains, False
    return chains, True


def _download_chain(chains: tuple[dict[int, list[bytes | None]], bool] | None, fields: Fields) -> list[str | None] | None:
    """The ``url_chain`` of the download in ``fields``: empty when the table was read and names none, null when it is unknown."""
    if chains is None:
        return None
    by_download, complete = chains
    urls = by_download.get(fields.values.get("download_id"))  # type: ignore[call-overload]
    if urls is None:
        return [] if complete else None
    return _chain_value(urls, fields)


def _chain_value(urls: list[bytes | None], fields: Fields) -> list[str | None]:
    chain: list[str | None] = []
    for index, url in enumerate(urls):
        converted, held = sqlite_value(url, "TEXT")
        if held is not None:
            fields.note("undecodable_columns", f"url_chain[{index}]", held)
        chain.append(converted if isinstance(converted, str) else None)
    return chain


@contextmanager
def _database(source: Source, directory: Path, notes: Notes) -> Iterator[tuple[sqlite3.Connection, dict[str, tuple[str, str]]] | None]:
    """A working copy of the database of ``source`` opened with its tables listed; None (reported) when it cannot be.

    Each file is copied into a directory of its own, so a copy that fails half way never leaves its files to the next one.
    """
    work = Path(tempfile.mkdtemp(dir=directory))
    connection: sqlite3.Connection | None = None
    try:
        try:
            copy = _copy_database(source, work, notes)
        except OSError as error:
            notes.add(W_DATABASE_UNREADABLE, error.strerror or "copy failed", source.relative)
            yield None
            return
        connection = sqlite3.connect(copy)
        connection.text_factory = SqliteText
        try:
            tables = _tables(connection)
        except sqlite3.DatabaseError as error:
            notes.add(W_DATABASE_UNREADABLE, str(error), source.relative)
            yield None
            return
        yield connection, tables
    finally:
        if connection is not None:
            connection.close()
        shutil.rmtree(work, ignore_errors=True)


def _sqlite_rows(
    capability: BrowserCapability, source: Source, directory: Path, notes: Notes, decryptor: ChromiumDecryptor | None = None
) -> Iterator[dict[str, Any]]:
    """The rows of one database file; a file or table that cannot be read gives what was read (10.11)."""
    with _database(source, directory, notes) as opened:
        if opened is None:
            return
        connection, tables = opened
        if capability.capability == "firefox_downloads":
            yield from _firefox_download_rows(capability, source, connection, tables, notes)
            return
        version = _database_version(connection, capability.engine)
        if capability.format == "autofill_profiles":
            yield from _autofill_profile_rows(Read(capability, source, notes), connection, tables, version)
            return
        present = [name for name in capability.table_names if name.lower() in tables]
        if not present:
            # A file outside the versions that have the tables is not at fault for lacking them (10.11「カタログと実際のファイルの違い」).
            if capability.expects_tables(version):
                notes.add(W_TABLE_ABSENT, f"table={','.join(capability.table_names)}", source.relative)
            return
        read = Read(capability, source, notes, decryptor)
        chains = _download_chains(connection, tables, read) if capability.capability == "chromium_downloads" else None
        for name in present:
            query = _build_query(connection, capability, tables, name)
            for column in query.undeclared:
                notes.add(W_UNDECLARED_COLUMN, f"column={column}", source.relative)
            yield from _table_rows(read, connection, query, version, chains)


def _autofill_profile_rows(
    read: Read, connection: sqlite3.Connection, tables: dict[str, tuple[str, str]], version: str | None
) -> Iterator[dict[str, Any]]:
    """One row per address of the version 112 and earlier layout, then one per ``guid`` only the trash or a side table names (ADR-0144)."""
    capability, source, notes = read.capability, read.source, read.notes
    if not any(name in tables for name in LAYOUT_TABLES):
        if capability.expects_tables(version):
            notes.add(W_TABLE_ABSENT, f"table={capability.table}", source.relative)
        return
    sides = Sides(connection, tables, read)
    if (capability.table or "").lower() in tables:
        query = _build_query(connection, capability, tables, capability.table or "")
        query.derive = sides.apply
        for column in query.undeclared:
            notes.add(W_UNDECLARED_COLUMN, f"column={column}", source.relative)
        yield from _table_rows(read, connection, query, version, None)
    yield from orphan_rows(read, sides, version)


def _bucket_storage_keys(source: Source, directory: Path) -> dict[int, str] | None:
    """The storage key of each bucket of the profile's ``WebStorage/QuotaManager``, by bucket id; None when it cannot be read.

    ``source`` is any file of the profile. The database is read from a working copy as every SQLite file is, but what goes wrong
    with it is reported by ``chromium_storage_buckets``, which reads it for its own rows: here it only leaves the site unknown.
    """
    path = source.profile.directory / "WebStorage" / "QuotaManager"
    try:
        if not _inside(path, source.artifact):
            return None
    except OSError:
        # A file that cannot even be looked at leaves the site unknown, like one that cannot be read.
        return None
    quota = Source(path=path, relative=path.relative_to(source.artifact).as_posix(), profile=source.profile, artifact=source.artifact)
    with _database(quota, directory, Notes()) as opened:
        if opened is None or "buckets" not in opened[1]:
            return None
        connection, tables = opened
        try:
            rows = connection.execute(f"SELECT id, storage_key FROM {_quote(tables['buckets'][0])}").fetchall()  # noqa: S608 -- quoted
        except sqlite3.DatabaseError:
            return None
    keys: dict[int, str] = {}
    for bucket_id, storage_key in rows:
        # The same check ``chromium_storage_buckets`` makes: a value of another storage class is not a key, whatever its bytes spell.
        if sqlite_mismatch(bucket_id, "INTEGER") or sqlite_mismatch(storage_key, "TEXT") or bucket_id is None or storage_key is None:
            continue
        converted, held = sqlite_value(storage_key, "TEXT")
        if held is None and isinstance(converted, str):
            keys[bucket_id] = converted
    return keys


#: The databases of a profile whose hosts name the hashed hosts of ``TransportSecurity``: the file, the table and the column (ADR-0145).
TRANSPORT_SECURITY_HOST_SOURCES = (
    ("History", "urls", "url", url_host),
    ("Network/Cookies", "cookies", "host_key", cookie_host),
    ("Cookies", "cookies", "host_key", cookie_host),
)


def _database_hosts(connection: sqlite3.Connection, table: str, column: str, extract: Callable[[str], str | None]) -> set[str]:
    """The distinct host names one column of one table holds; raises ``sqlite3.DatabaseError`` when it cannot be read to its end."""
    hosts: set[str] = set()
    cursor = connection.execute(f"SELECT {_quote(column)} FROM {_quote(table)}")  # noqa: S608 -- every identifier goes through _quote
    while batch := cursor.fetchmany(1000):
        for (value,) in batch:
            # Only TEXT that is valid UTF-8 names a host; another value names none.
            converted, held = sqlite_value(value, "TEXT")
            if held is None and isinstance(value, SqliteText) and isinstance(converted, str):
                host = extract(converted)
                name = candidate_name(host) if host else None
                if name is not None:
                    hosts.add(name)
    return hosts


def _profile_hosts(source: Source, directory: Path, notes: Notes) -> dict[str, str]:
    """The host names of the profile of ``source`` by their ``TransportSecurity`` hash (ADR-0145).

    Each database is read from a working copy as any SQLite file is. One that cannot be read is reported and gives no host of its
    own; the others still do. A file or table the profile lacks gives none, without a warning.
    """
    names: dict[str, str] = {}
    for relative, table, column, extract in TRANSPORT_SECURITY_HOST_SOURCES:
        path = source.profile.directory / relative
        if not _inside(path, source.artifact):
            continue
        database = Source(path=path, relative=path.relative_to(source.artifact).as_posix(), profile=source.profile, artifact=source.artifact)
        with _database(database, directory, notes) as opened:
            if opened is None or table not in opened[1]:
                continue
            try:
                hosts = _database_hosts(opened[0], opened[1][table][0], column, extract)
            except sqlite3.DatabaseError as error:
                notes.add(W_DATABASE_UNREADABLE, f"{error}; no host of this database was used", database.relative)
                continue
        names.update({host_hash(host): host for host in hosts})
    return names


def _transport_security_rows(read: Read, directory: Path) -> Iterator[dict[str, Any]]:
    """The rows of a ``TransportSecurity`` file, each with the host its hash matches among the hosts of the same profile (ADR-0145)."""
    names: dict[str, str] | None = None
    for row in json_rows(read):
        if names is None:
            names = _profile_hosts(read.source, directory, read.notes)
        held = row.get("host_hash")
        row["host"] = names.get(held) if isinstance(held, str) else None
        yield row


def _firefox_idb_rows(capability: BrowserCapability, source: Source, directory: Path, notes: Notes) -> Iterator[dict[str, Any]]:
    """The rows of one Firefox IndexedDB database file (10.11「FirefoxのIndexedDB」)."""
    with _database(source, directory, notes) as opened:
        if opened is not None:
            yield from firefox_idb_rows(Read(capability, source, notes), opened[0], opened[1], _database_version(opened[0], "firefox"))


def _firefox_ls_rows(capability: BrowserCapability, source: Source, directory: Path, notes: Notes) -> Iterator[dict[str, Any]]:
    """The rows of one Firefox Local Storage database file (10.11「FirefoxのLocal Storage」)."""
    with _database(source, directory, notes) as opened:
        if opened is not None:
            yield from firefox_ls_rows(Read(capability, source, notes), opened[0], opened[1], _database_version(opened[0], "firefox"))


def _table_rows(
    read: Read,
    connection: sqlite3.Connection,
    query: _Query,
    version: str | None,
    chains: tuple[dict[int, list[bytes | None]], bool] | None,
) -> Iterator[dict[str, Any]]:
    source, notes = read.source, read.notes
    try:
        cursor = connection.execute(query.sql)
    except sqlite3.DatabaseError as error:
        notes.add(W_DATABASE_UNREADABLE, str(error), source.relative)
        return
    counter = -1
    while True:
        try:
            raw = cursor.fetchone()
        except sqlite3.DatabaseError as error:
            notes.add(W_DATABASE_UNREADABLE, f"{error}; the rows before it were kept", source.relative)
            return
        if raw is None:
            return
        counter += 1
        fields = Fields(db_version=version, source_table=query.source_table)
        row_id = raw[0] if query.rowid else counter
        for column, value in zip(query.declared, raw[1 : 1 + len(query.declared)], strict=True):
            fill(fields, column, value, source=source, notes=notes)
        for name, value in zip(query.undeclared, raw[1 + len(query.declared) :], strict=True):
            fill_undeclared(fields, name, value)
        if query.derive is not None:
            query.derive(fields)
        if _derive_columns(read, fields, version, chains):
            yield shape(read, row_id, version, fields)


def _derive_columns(read: Read, fields: Fields, version: str | None, chains: tuple[dict[int, list[bytes | None]], bool] | None) -> bool:
    """The columns a capability derives from the columns it read; False for a row the capability leaves out (a visit that is no search)."""
    capability = read.capability
    if capability.format == "url_search":
        return _search_columns(fields)
    if capability.capability == "chromium_downloads":
        fields.values["url_chain"] = _download_chain(chains, fields)
    elif capability.capability == "chromium_storage_buckets":
        _bucket_columns(fields, read.source)
    elif isinstance(read.decryptor, ChromiumDecryptor) and capability.capability in DECRYPTED_COLUMNS:
        _decrypt_column(read, fields, read.decryptor, version)
    return True


def _search_columns(fields: Fields) -> bool:
    """Add the search columns of a visit whose URL a rule matches (ADR-0126); False for a visit that is no search."""
    url = fields.values.get("url")
    search = search_engines.find(url if isinstance(url, str) else None)
    if search is None:
        return False
    fields.values.update(engine=search.engine, search_parameter=search.parameter, search_term=search.term)
    if search.term is None:
        fields.note("undecodable_columns", "search_term", search.raw)
    return True


def _decrypt_column(read: Read, fields: Fields, decryptor: ChromiumDecryptor, version: str | None) -> None:
    """Open the encrypted value of the row into its ``decrypted_*`` column; a value that does not open stays null and is reported (10.11, ADR-0120)."""
    capability, source = read.capability.capability, read.source
    cipher_column, plain_column = DECRYPTED_COLUMNS[capability]
    held = fields.values.get(cipher_column)
    if not isinstance(held, str) or not held:
        return
    host_key = fields.values.get("host_key")
    number = numeric_version(version)
    host_bound = capability == "chromium_cookies" and number is not None and number >= HOST_BOUND_COOKIE_VERSION
    outcome = decryptor.decrypt(bytes.fromhex(held), source.profile, host_key=host_key if isinstance(host_key, str) else None, host_bound=host_bound)
    fields.values[plain_column] = outcome.text
    note_failure(read.notes, outcome, source)


def _bucket_columns(fields: Fields, source: Source) -> None:
    """The columns of a bucket the runner adds: the storage key split into its origin and top-level site, and whether its folder is there.

    The folder is ``WebStorage/<id>`` beside ``QuotaManager``; a link that leads out of the artifact is not a folder of it
    (10.11「Chromiumのストレージのバケット」).
    """
    storage_key = fields.values.get("storage_key")
    if isinstance(storage_key, str):
        fields.values["origin"], fields.values["top_level_site"] = split_storage_key(storage_key)
    bucket_id = fields.values.get("bucket_id")
    if isinstance(bucket_id, int) and bucket_id >= 0:
        fields.values["folder_present"] = int(present_in_artifact(source.path.parent / str(bucket_id), source.artifact))


def _firefox_download_rows(
    capability: BrowserCapability,
    source: Source,
    connection: sqlite3.Connection,
    tables: dict[str, tuple[str, str]],
    notes: Notes,
) -> Iterator[dict[str, Any]]:
    """One row per ``downloads/destinationFileURI`` annotation, with the page's ``downloads/metaData`` (10.11「Firefoxのダウンロード」)."""
    missing = next((name for name in FIREFOX_DOWNLOAD_TABLES if name not in tables), None)
    if missing is not None:
        notes.add(W_TABLE_ABSENT, f"table={missing}", source.relative)
        return
    by_name = {column.name: column for column in capability.columns}
    version = _database_version(connection, "firefox")
    try:
        cursor = connection.execute(FIREFOX_DOWNLOADS_SQL, (FIREFOX_METADATA_ANNOTATION, FIREFOX_DESTINATION_ANNOTATION))
    except sqlite3.DatabaseError as error:
        notes.add(W_DATABASE_UNREADABLE, str(error), source.relative)
        return
    while True:
        try:
            raw = cursor.fetchone()
        except sqlite3.DatabaseError as error:
            notes.add(W_DATABASE_UNREADABLE, f"{error}; the rows before it were kept", source.relative)
            return
        if raw is None:
            return
        row_id, place_id, destination, date_added, meta, url, title = raw
        fields = Fields()
        fill(fields, by_name["place_id"], place_id, source=source, notes=notes)
        fill(fields, by_name["url"], url, source=source, notes=notes)
        fill(fields, by_name["title"], title, source=source, notes=notes)
        fill(fields, by_name["destination_file_uri"], destination, source=source, notes=notes)
        fill(fields, by_name["date_added"], date_added, source=source, notes=notes)
        _firefox_meta_data(fields, by_name, meta, source, notes)
        yield shape(Read(capability, source, notes), row_id, version, fields)


def _firefox_meta_data(fields: Fields, by_name: dict[str, Column], raw: object, source: Source, notes: Notes) -> None:
    """``meta_data`` is the annotation's JSON object; a value that is not one is kept as its text in ``details``."""
    if raw is None:
        return
    text, held = sqlite_value(raw, "TEXT")
    if held is not None:
        fields.note("undecodable_columns", "meta_data", held)
        return
    try:
        parsed = json.loads(str(text))
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        fields.note("meta_data_raw", "content", text)
        return
    fields.values["meta_data"] = parsed
    end_time = parsed.get("endTime")
    if end_time is not None and not isinstance(end_time, bool):
        fill(fields, by_name["end_time"], end_time, source=source, notes=notes)


# ----------------------------------------------------------------------
# Running a capability
# ----------------------------------------------------------------------


def _inside(path: Path, artifact_path: Path, *, directory: bool = False) -> bool:
    """Whether ``path`` is a file (a directory, for LevelDB) of the artifact itself: a link that leads out of it is never read."""
    return (path.is_dir() if directory else path.is_file()) and path.resolve().is_relative_to(artifact_path.resolve())


def _sources(capability: BrowserCapability, profiles: list[Profile], artifact_path: Path) -> Iterator[Source]:
    """The files of ``capability`` in the profiles of its engine; a root-scope capability reads each root once."""
    seen: set[Path] = set()
    for profile in profiles:
        if profile.engine != capability.engine or (
            profile.local and profile.engine == "chromium" and capability.capability not in CHROMIUM_LOCAL_CAPABILITIES
        ):
            continue
        base = profile.root if capability.scope == "root" else profile.directory
        if capability.scope == "root":
            if profile.root in seen:
                continue
            seen.add(profile.root)
        for pattern in capability.files:
            paths = sorted(base.glob(pattern)) if any(char in pattern for char in "*?[") else [base / pattern]
            for path in paths:
                if path not in seen and _inside(path, artifact_path, directory=capability.format in ("leveldb", "blockfile", "simple", "cache2")):
                    seen.add(path)
                    yield Source(path=path, relative=path.relative_to(artifact_path).as_posix(), profile=profile, artifact=artifact_path)


def _leveldb_rows(read: Read, directory: Path, bucket_keys: dict[Path, dict[int, str] | None]) -> Iterator[dict[str, Any]]:
    """The rows of one LevelDB directory with the reader of its capability."""
    if read.capability.capability != "chromium_file_system_entries":
        return LEVELDB_READERS.get(read.capability.capability, dom_storage_rows)(read)
    profile = read.source.profile.directory

    def buckets() -> dict[int, str] | None:
        # The buckets of a profile are read once, however many ``Paths`` directories under ``WebStorage/`` ask.
        if profile not in bucket_keys:
            bucket_keys[profile] = _bucket_storage_keys(read.source, directory)
        return bucket_keys[profile]

    return file_system_entry_rows(read, buckets)


def _decryptor(capability: str, decryption: BrowserDecryption | None, artifact_path: Path) -> ChromiumDecryptor | FirefoxDecryptor | None:
    """The decryptor of a run with ``--secrets`` for a capability that decrypts; ``None`` otherwise."""
    if decryption is None:
        return None
    if capability in DECRYPTED_COLUMNS or capability in SESSION_CAPABILITIES or capability in BOOKMARK_CAPABILITIES:
        return ChromiumDecryptor(decryption, artifact_path)
    return FirefoxDecryptor(decryption, artifact_path) if capability == "firefox_logins" else None


def _rows(context: RunContext, artifact_path: Path, profiles: list[Profile], directory: Path, notes: Notes) -> Iterator[dict[str, Any]]:
    capability = load_catalog().get(context.capability)
    if capability is None:
        msg = f"E_INPUT_UNSUPPORTED_TYPE: {context.capability} is not a browser capability"
        raise ValueError(msg)
    bucket_keys: dict[Path, dict[int, str] | None] = {}
    # The replays of a WebCache's logs are kept beside the capability directories, shared with the other capabilities and runs (ADR-0080).
    readers: dict[str, Callable[[Read], Iterator[dict[str, Any]]]] = {
        **FILE_READERS,
        "webcache": functools.partial(webcache_rows, shared=shared_dir(artifact_path, context.output_dir)),
    }
    decryption = context.browser_decryption
    decryptor = _decryptor(capability.capability, decryption, artifact_path)
    for source in _sources(capability, profiles, artifact_path):
        raise_if_canceled(f"reading {source.relative}")
        if capability.format in ("sqlite", "url_search", "firefox_idb", "firefox_ls", "autofill_profiles"):
            yield from _database_rows(capability, source, directory, notes, decryptor)
        elif capability.format == "snss":
            yield from session_rows(Read(capability, source, notes, decryptor))
        elif capability.format in readers:
            yield from readers[capability.format](Read(capability, source, notes))
        elif capability.format == "simple":
            yield from SIMPLE_READERS[capability.capability](Read(capability, source, notes))
        elif capability.format == "leveldb":
            yield from _leveldb_rows(Read(capability, source, notes), directory, bucket_keys)
        elif capability.capability == "chromium_transport_security":
            yield from _transport_security_rows(Read(capability, source, notes), directory)
        else:
            yield from json_rows(Read(capability, source, notes, decryptor))


def _database_rows(
    capability: BrowserCapability, source: Source, directory: Path, notes: Notes, decryptor: ChromiumDecryptor | FirefoxDecryptor | None
) -> Iterator[dict[str, Any]]:
    """The rows of one SQLite file, read as the format of the capability says."""
    if capability.format == "firefox_idb":
        return _firefox_idb_rows(capability, source, directory, notes)
    if capability.format == "firefox_ls":
        return _firefox_ls_rows(capability, source, directory, notes)
    return _sqlite_rows(capability, source, directory, notes, decryptor)  # type: ignore[arg-type]


def _run_browser(
    source_name: str,
    merge: Callable[..., Path],
    context: RunContext,
    artifact_path: Path,
) -> Path:
    """Read the profiles of ``artifact_path`` and merge the rows of ``context.capability``."""
    require_input_path(artifact_path, "browser directory")
    profiles = find_profiles(artifact_path)
    if not profiles:
        msg = f"E_INPUT_NOT_FOUND: no browser profile in {artifact_path}"
        raise FileNotFoundError(msg)
    notes = Notes()
    directory = context.output_dir / context.capability / TEMP_DIR_NAME
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    try:
        records = (
            {"_source": source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id, **row}
            for row in _rows(context, artifact_path, profiles, directory, notes)
        )
        db_path = merge(context=context, incoming=records)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    context.warnings.extend(notes.warnings(capability=context.capability, source=source_name))
    return db_path


class BrowserRunner(BaseRunner):
    """Reads the browser capabilities that hold at most one time per row (pattern A)."""

    supported_artifact_types = (ArtifactType.BROWSER_DIR,)
    merge_operation = "browser merge"
    #: 2: a row of an Edge session file is named and read by Edge's command table (ADR-0095).
    #: 3: the namespace marker of an old Chromium's Session Storage has no storage key and no map (ADR-0096).
    #: 4: chromium_extension_storage also reads the stores of extension state, rules and scripts (ADR-0099).
    #: 5: the rows of a WITHOUT ROWID table are numbered from 0 in primary key order (ADR-0104).
    #: 6: chromium_file_system_origins and chromium_file_system_entries are read (ADR-0116).
    #: 7: chromium_cookies and chromium_logins have a decrypted column (ADR-0120).
    #: 8: a version 5 session file is read with the profile's key when the run has secrets (ADR-0120).
    #: 9: chromium_bookmarks also reads Bookmarks.bak (ADR-0122).
    #: 10: chromium_session_frames and chromium_session_form_controls are read (ADR-0124).
    #: 11: chromium_url_search_terms and firefox_url_search_terms are read by the rules of search_engines.yaml (ADR-0126).
    #: 12: chromium_session_frames and chromium_session_form_controls open a version 5 session file with the profile's key (ADR-0124).
    #: 13: chromium_addresses and chromium_address_tokens also read the tables of versions 107 to 133 and Edge's, with source_table;
    #: chromium_server_addresses is read (ADR-0144).
    #: 14: chromium_address_edge_extended is read (ADR-0148); the Chromium local profiles are found (ADR-0146) and chromium_bookmarks
    #: reads the encrypted and account bookmark files (ADR-0147), which the child-table runner carries.
    #: 15: a flag 3 App-Bound key is looked for in all three CNG key stores, and its absence is reported as no_ksp_key (ADR-0149).
    #: 16: chromium_permission_actions is read (ADR-0158).
    #: 17: firefox_disabled_hosts, firefox_signons_disabled_hosts and firefox_signons_deleted_logins are read (ADR-0159).
    #: 18: a user directory with Internet Explorer's files is a browser_dir input of its own (ADR-0160).
    #: 19: ie_webcache_entries, ie_webcache_cookies and ie_webcache_hsts are read (the pattern-B runner carries them, ADR-0160).
    runner_version = 19

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the files are read in-process (see module docstring).
        del tool_path
        return _run_browser(self.source_name, self._merge_and_export, context, artifact_path)


class BrowserChildTableRunner(ChildTableRunner):
    """Reads the browser capabilities that hold two or more times per row: a parent row per record, a child row per time."""

    supported_artifact_types = (ArtifactType.BROWSER_DIR,)
    merge_operation = "browser merge"
    #: 2: chromium_extensions has install_time as a time of its own (a row's value changed, ADR-0060).
    #: 3: a site-data estimate that is NaN or an infinity is a string and the record stays readable (ADR-0099).
    #: 4: firefox_sessions also holds a tab's typed value, form data and session storage (ADR-0104).
    #: 5: chromium_storage_buckets is read (ADR-0116).
    #: 6: chromium_cache also reads simple-format caches and has cache_format, entry_hash and service_worker_resource_id (ADR-0119).
    #: 7: chromium_credit_cards is read and has a decrypted column (ADR-0120).
    #: 8: firefox_logins has decrypted columns (ADR-0120).
    #: 9: the profile of an Opera directory, which holds Local State itself, is named by the directory (ADR-0122).
    #: 10: chromium_keywords has show_in_default_list, instant_url, search_terms_replacement_key and instant_url_post_params as columns (ADR-0122).
    #: 11: chromium_sync_data decodes the other data types and the DataTypeState (ADR-0123).
    #: 12: chromium_shared_proto_db is read (ADR-0125).
    #: 13: firefox_logins has decrypted_with_unverified_key (ADR-0128).
    #: 14: chromium_addresses and chromium_address_tokens also read the tables of versions 107 to 133 and Edge's, with source_table;
    #: chromium_autofill_profiles is read (ADR-0144); chromium_transport_security is read (ADR-0145).
    #: 15: chromium_cache and chromium_code_cache read the Chromium local profiles (ADR-0146); chromium_bookmarks reads the encrypted and
    #: account bookmark files (ADR-0147).
    #: 16: a flag 3 App-Bound key is looked for in all three CNG key stores, and its absence is reported as no_ksp_key (ADR-0149).
    #: 17: chromium_credit_cards has is_user_confirmed as a column (Web Data version 153).
    #: 18: chromium_content_settings is read (ADR-0158).
    #: 19: chromium_top_sites_thumbnails, firefox_legacy_downloads, firefox_signons and firefox_host_permissions are read (ADR-0159).
    #: 20: ie_index_dat is read (ADR-0160).
    #: 21: ie_webcache_entries, ie_webcache_cookies and ie_webcache_hsts are read, with the logs of a dirty WebCache applied (ADR-0160).
    #: 22: an iedownload row's fourth and fifth strings are named by the shape of the fourth, and download_url is a default field (ADR-0179).
    #: 23: a damaged ESE log segment is replaced by its valid spare sector, so a WebCache replay keeps the commits the segment held (F-0074).
    #:     ie_index_dat has allocation_state, and the records an index.dat frees are kept as rows (ADR-0184).
    #:     an index.dat file size of 2**63 or more is null with the number kept in details, and no longer stops the merge (F-0075).
    #:     a table whose page tree loops back is read once per leaf and reported as stopped being readable, not read again from a repeated leaf (F-0076).
    #:     a log whose header declares an impossible geometry is an unreadable log, so a WebCache replay no longer applies it (F-0077).
    #:     a dirty WebCache whose database header fails its checksum is read as it is, not replayed from (F-0080).
    #:     an index.dat string that starts outside the record's variable area or has no end is null, kept in details.invalid_columns (F-0081).
    #: 24: firefox_cookies reads expiry as milliseconds from cookies.sqlite version 16 on (seconds before), and no longer as seconds in all files.
    runner_version = 24

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        # tool_path is unused: the files are read in-process (see module docstring).
        del tool_path
        capability = load_catalog().get(context.capability)
        if capability is None or not capability.multi_time:
            msg = f"E_INPUT_UNSUPPORTED_TYPE: {context.capability} is not a browser capability with two or more times in a row"
            raise ValueError(msg)
        return _run_browser(self.source_name, self._merge_and_export, context, artifact_path)


__all__ = ["BrowserChildTableRunner", "BrowserRunner"]
