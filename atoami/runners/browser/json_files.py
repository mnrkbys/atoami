# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The JSON and mozlz4 capabilities of the browser runners (docs/design/10-normalized-schema.md 10.11).

Which JSON value is a row differs by file, so each capability has a function here that lists its rows; what a value becomes is
decided by the catalog's column declarations, as for a SQLite table. A file that cannot be read gives no rows and
``W_BROWSER_JSON_INVALID``; the other files are still read.
"""

from __future__ import annotations

import json
import re
import struct
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from dissect.util.compression import lz4
from dissect.util.exceptions import CorruptDataError

from atoami.runners.browser.convert import JsonNumber, load_json
from atoami.runners.browser.decrypt import FIREFOX_LOGIN_COLUMNS, ChromiumDecryptor, FirefoxDecryptor, note_failure
from atoami.runners.browser.indexeddb_keys import dumps, readable
from atoami.runners.browser.rows import W_BOOKMARKS_ENCRYPTED, W_JSON_INVALID, W_VALUE_TYPE_MISMATCH, Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from atoami.runners.browser.catalog import Column
    from atoami.runners.ese import Notes

MOZLZ4_MAGIC = b"mozLz40\x00"
MOZLZ4_HEADER = len(MOZLZ4_MAGIC) + 4
#: The largest expanded session file read; the size is the file's own claim, so it is bounded before it is allocated.
MOZLZ4_MAX_SIZE = 1 << 28
INT64_LIMIT = 1 << 63
EXTENSIONS_DIRECTORY = "Extensions"
MANIFEST_NAME = "manifest.json"
BOOKMARKS = "chromium_bookmarks"
#: The names of the encrypted bookmark files start with this (``EncryptedBookmarks2``, ``EncryptedAccountBookmarks2``, ...; ADR-0147).
ENCRYPTED_PREFIX = "Encrypted"
_SETTINGS_CONSUMED = ("manifest", "active_permissions", "granted_permissions")
#: The keys of a session tab the row derives its columns from instead of storing them as they are.
_SESSION_CONSUMED = ("entries", "index")


class _StructureError(ValueError):
    """A valid JSON document whose containers are not the ones the capability reads."""


def _expect(value: object, kind: type, what: str) -> Any:  # noqa: ANN401 -- the checked value
    """``value`` when it is absent or a ``kind``; a document that holds another type there is not read at all."""
    if value is not None and not isinstance(value, kind):
        msg = f"{what} is not a {kind.__name__}"
        raise _StructureError(msg)
    return value


def _plain(value: object) -> object:
    """A parsed JSON value as plain Python: the literal of a fractional number becomes a float."""
    if isinstance(value, JsonNumber):
        return float(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


class _RawJson(str):
    """JSON text already written, which a JSON column stores as it is instead of writing the string again."""

    __slots__ = ()


def _dump_exact(value: object) -> _RawJson:
    """Compact JSON text that keeps the literal of every number as the file wrote it (``1.3363300264170952e+16`` stays that, not a float's ``repr``)."""
    if isinstance(value, JsonNumber):
        return _RawJson(value)
    if isinstance(value, dict):
        return _RawJson("{" + ",".join(f"{dumps(str(key))}:{_dump_exact(item)}" for key, item in value.items()) + "}")
    if isinstance(value, list):
        return _RawJson("[" + ",".join(_dump_exact(item) for item in value) + "]")
    return _RawJson(dumps(value))


def _dump(value: object) -> str:
    """Compact JSON text; a lone surrogate, which UTF-8 cannot hold, stays as a ``\\uXXXX`` escape (10.11「列の変換規則」)."""
    return dumps(_plain(value))


# ----------------------------------------------------------------------
# Reading a file
# ----------------------------------------------------------------------


def _mozlz4(data: bytes) -> bytes:
    """The JSON bytes of a ``mozLz40\\0`` file: the magic, the expanded size (little endian) and one LZ4 block."""
    if not data.startswith(MOZLZ4_MAGIC) or len(data) < MOZLZ4_HEADER:
        msg = "not a mozLz4 file"
        raise ValueError(msg)
    (size,) = struct.unpack_from("<I", data, len(MOZLZ4_MAGIC))
    if size > MOZLZ4_MAX_SIZE:
        msg = "expanded size is too large"
        raise ValueError(msg)
    expanded = bytes(lz4.decompress(data[MOZLZ4_HEADER:], uncompressed_size=size))
    if len(expanded) != size:
        msg = "expanded size differs from the header"
        raise ValueError(msg)
    return expanded


def _parse(data: bytes, relative: str, notes: Notes, *, compressed: bool) -> Any:  # noqa: ANN401 -- JSON
    """The parsed JSON object of the bytes of a file, or None (with ``W_BROWSER_JSON_INVALID``) when they are not one."""
    try:
        document = load_json((_mozlz4(data) if compressed else data).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError, CorruptDataError) as error:
        reason = "not valid JSON" if not compressed or isinstance(error, (UnicodeDecodeError, json.JSONDecodeError)) else str(error)
        notes.add(W_JSON_INVALID, reason, relative)
        return None
    if not isinstance(document, dict):
        notes.add(W_JSON_INVALID, "the top level is not an object", relative)
        return None
    return document


def read_document(path: Path, relative: str, notes: Notes, *, compressed: bool) -> Any:  # noqa: ANN401 -- JSON
    """The parsed JSON object of a file, or None (with ``W_BROWSER_JSON_INVALID``) when it cannot be read as one."""
    try:
        data = path.read_bytes()
    except OSError as error:
        notes.add(W_JSON_INVALID, error.strerror or "read failed", relative)
        return None
    return _parse(data, relative, notes, compressed=compressed)


def _encrypted_bookmark_document(read: Read) -> Any:  # noqa: ANN401 -- JSON
    """The JSON object of an encrypted bookmark file, opened whole with the profile's ``v10`` or ``v20`` key (ADR-0147).

    The file is one ciphertext (the provider's prefix, the nonce, the data and the tag) with no other header. Without ``--secrets`` it is
    reported and not read; a key that does not open it gives the warnings every encrypted value gives. The plaintext stays in this
    function's memory: it is parsed and dropped, and goes nowhere else.
    """
    source, notes = read.source, read.notes
    decryptor = read.decryptor
    if not isinstance(decryptor, ChromiumDecryptor):
        notes.add(W_BOOKMARKS_ENCRYPTED, "no --secrets for this run", source.relative)
        return None
    try:
        data = source.path.read_bytes()
    except OSError as error:
        notes.add(W_JSON_INVALID, error.strerror or "read failed", source.relative)
        return None
    outcome = decryptor.decrypt_raw(data, source.profile)
    note_failure(notes, outcome, source)
    if outcome.data is None:
        return None
    return _parse(outcome.data, source.relative, notes, compressed=False)


# ----------------------------------------------------------------------
# Values of declared columns (10.11「列の変換規則」)
# ----------------------------------------------------------------------


def _get(obj: object, path: str) -> object:
    """The value at a ``.`` separated key path; None when a key is missing or a step is not an object."""
    current = obj
    for key in path.split("."):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


_MISMATCH = object()


def _declared_form(declared: str, value: object) -> object:
    """``value`` in the form the declared type stores, or :data:`_MISMATCH` when its type is another."""
    if declared == "INTEGER":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int) and -INT64_LIMIT <= value < INT64_LIMIT:
            return value
    elif declared == "REAL":
        if isinstance(value, (int, JsonNumber)) and not isinstance(value, bool):
            return float(value)
    elif declared == "TEXT":
        if isinstance(value, str) and not isinstance(value, JsonNumber):
            return value
        if isinstance(value, (dict, list)):
            return _dump(value)
    return _MISMATCH


def _convert(column: Column, value: object) -> tuple[object, bool]:
    """A JSON value as ``(column value, mismatch)``: the stored form of the declared type, or the value as text when it differs."""
    if value is None:
        return None, False
    if isinstance(value, _RawJson):
        return str(value), False
    if column.json:
        return _dump(value), False
    form = _declared_form(column.declared_type, value)
    if form is not _MISMATCH:
        return form, False
    # Another type: the value is kept as it is, as text for an object or an array.
    return (_dump(value) if isinstance(value, (dict, list)) else _plain(value)), True


def _set(fields: Fields, column: Column, value: object, read: Read) -> None:
    if value is None:
        return
    if isinstance(value, str) and readable(value) is None:
        # Not well-formed Unicode (UTF-8 cannot hold it): the column is null and the string is kept as its UTF-16BE bytes,
        # derived from the string, not read from the file (10.11「列の変換規則」).
        fields.note("undecodable_columns", column.name, value.encode("utf-16-be", errors="surrogatepass").hex())
        return
    if column.time is not None:
        fill_time(fields, column, value)
        return
    converted, mismatch = _convert(column, value)
    if mismatch:
        fields.note("mismatched_columns", column.name, converted)
        read.notes.add(W_VALUE_TYPE_MISMATCH, f"column={column.name}", read.source.relative)
    else:
        fields.values[column.name] = converted


def _undeclared(obj: dict[str, Any], declared: set[tuple[str, ...]], consumed: tuple[str, ...]) -> dict[str, object]:
    """The keys of ``obj`` the catalog does not declare, as ``{dotted path: value}``.

    A key that is the start of a declared path is entered; a declared path is not reported, and neither are ``consumed`` keys.
    """
    found: dict[str, object] = {}

    def walk(current: dict[str, Any], prefix: tuple[str, ...]) -> None:
        for key, value in current.items():
            path = (*prefix, key)
            if path in declared or (not prefix and key in consumed):
                continue
            if isinstance(value, dict) and any(other[: len(path)] == path for other in declared):
                walk(value, path)
            else:
                found[".".join(path)] = _plain(value)

    walk(obj, ())
    return found


def _emit(  # noqa: PLR0913 -- the parts of one row
    read: Read,
    obj: dict[str, Any],
    row_id: int,
    *,
    values: dict[str, object] | None = None,
    times: dict[str, object] | None = None,
    consumed: tuple[str, ...] = (),
    group: str = "undeclared_keys",
    profile: str | None = None,
) -> dict[str, Any]:
    """One row from a JSON object: its declared keys, the values the capability derived, and the remaining keys in ``details``."""
    fields = Fields()
    declared: set[tuple[str, ...]] = set()
    for column in read.capability.columns:
        if column.source is None:
            continue
        declared.add(tuple(column.source.split(".")))
        _set(fields, column, _get(obj, column.source), read)
    by_name = {column.name: column for column in read.capability.columns}
    for name, value in (values or {}).items():
        _set(fields, by_name[name], value, read)
    for name, value in (times or {}).items():
        if value is not None:
            fill_time(fields, by_name[name], value)
    extra = _undeclared(obj, declared, consumed)
    if extra:
        fields.details[group] = extra
    return shape(read, row_id, None, fields, profile=profile)


# ----------------------------------------------------------------------
# chromium_bookmarks
# ----------------------------------------------------------------------


def _bookmark_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    roots = _expect(document.get("roots"), dict, "roots")
    if roots is None:
        return
    counter = 0
    stack: list[tuple[str, dict[str, Any], str | None, int | None]] = []
    for root_key, root in reversed(list(roots.items())):
        if isinstance(root, dict):
            stack.append((root_key, root, None, None))
    while stack:
        root_key, node, parent_id, position = stack.pop()
        meta = node.get("meta_info")
        yield _emit(
            read,
            node,
            counter,
            values={"parent_id": parent_id, "root": root_key, "position": position, "meta_info": {} if meta is None else meta},
            consumed=("children",),
        )
        counter += 1
        children = _expect(node.get("children"), list, "children")
        if children is not None:
            identifier = node.get("id")
            parent = identifier if isinstance(identifier, str) else None
            stack.extend(
                (root_key, children[index], parent, index) for index in range(len(children) - 1, -1, -1) if isinstance(children[index], dict)
            )


# ----------------------------------------------------------------------
# chromium_extensions
# ----------------------------------------------------------------------


def _manifest(read: Read, profile_directory: Path, extension_path: object) -> dict[str, Any] | None:
    """The ``manifest.json`` of an extension from the profile's ``Extensions/`` directory; None when it may not or cannot be read.

    The file must be a file of the artifact: an absolute path, a ``..`` element or a link that leads out of ``Extensions/`` is
    never followed, because the file would then be the analysis host's own (10.11「Chromiumの拡張」).
    """
    if not isinstance(extension_path, str) or not extension_path:
        return None
    parts = extension_path.replace("\\", "/").split("/")
    if extension_path[0] in "/\\" or (len(extension_path) > 1 and extension_path[1] == ":") or ".." in parts:
        return None
    base = profile_directory / EXTENSIONS_DIRECTORY
    target = base.joinpath(*parts) / MANIFEST_NAME
    try:
        artifact = read.source.artifact.resolve()
        resolved_base = base.resolve()
        if not (resolved_base.is_relative_to(artifact) and target.resolve().is_relative_to(resolved_base) and target.is_file()):
            return None
    except OSError:
        return None
    relative = target.relative_to(read.source.artifact).as_posix()
    manifest = read_document(target, relative, read.notes, compressed=False)
    return manifest if isinstance(manifest, dict) else None


def _extension_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    settings = _expect(_get(document, "extensions.settings"), dict, "extensions.settings")
    if settings is None:
        return
    for row_id, (extension_id, value) in enumerate(settings.items()):
        entry = value if isinstance(value, dict) else {}
        manifest, source = entry.get("manifest"), None
        if isinstance(manifest, dict):
            source = "settings"
        else:
            manifest = _manifest(read, read.source.profile.directory, entry.get("path"))
            source = "file" if manifest is not None else None
        manifest = manifest if isinstance(manifest, dict) else {}
        permissions = {label: entry[key] for label, key in (("active", "active_permissions"), ("granted", "granted_permissions")) if key in entry}
        yield _emit(
            read,
            entry,
            row_id,
            values={
                "extension_id": extension_id,
                "name": manifest.get("name"),
                "version": manifest.get("version"),
                "description": manifest.get("description"),
                "manifest_source": source,
                "permissions": permissions,
            },
            consumed=_SETTINGS_CONSUMED,
            group="settings",
        )


# ----------------------------------------------------------------------
# chromium_content_settings and chromium_permission_actions (ADR-0158)
# ----------------------------------------------------------------------

#: The times kept inside ``setting``, per content type: ``{key in setting: column}``. They are JSON doubles holding
#: ``base::Time::ToInternalValue()``, which is webkit microseconds.
_SETTING_TIMES = {
    "site_engagement": {"lastEngagementTime": "last_engagement_time", "lastShortcutLaunchTime": "last_shortcut_launch_time"},
    "media_engagement": {"lastMediaPlaybackTime": "last_media_playback_time"},
}
#: ``base::TimeDeltaToValue`` writes the duration as a decimal string of microseconds.
_INTEGER_TEXT = re.compile(r"-?\d+")
#: A longer string of digits is no 64-bit integer, and ``int`` refuses past 4300 digits.
_MAX_INTEGER_TEXT = 21
#: A power of ten past which a JSON number is no time and is not expanded to digits (``1e999999999`` would be a gigabyte).
_MAX_DIGITS = 30


def _setting_microseconds(value: object) -> str | None:
    """The microseconds of a JSON number inside ``setting``, as the integer text the time column converts; None when it is no number.

    The digits of the literal are read (``1.3363300264170952e+16`` and ``13363300264170952.0`` are the same count), not the float they
    round to, and anything below a microsecond is dropped (10.11「列の変換規則」). A number too large to expand is handed on as written,
    which the column then keeps as an unconvertible time.
    """
    if isinstance(value, bool) or not isinstance(value, (int, JsonNumber)):
        return None
    try:
        number = Decimal(str(value))
        return str(int(number)) if number.adjusted() <= _MAX_DIGITS else str(value)
    except ArithmeticError:
        # An exponent Decimal cannot hold (``1e99999999999999999999``): handed on as written, like a number too large to expand.
        return str(value)


def _lifetime(value: object) -> int | None:
    """The microseconds of a ``lifetime``; None when the value is not an integer or a decimal string of one that fits 64 bits."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and len(value) <= _MAX_INTEGER_TEXT and _INTEGER_TEXT.fullmatch(value):
        value = int(value)
    return value if isinstance(value, int) and -INT64_LIMIT <= value < INT64_LIMIT else None


def _setting_times(content_type: str, entry: dict[str, Any]) -> dict[str, object]:
    setting = entry.get("setting")
    if not isinstance(setting, dict):
        return {}
    return {column: _setting_microseconds(setting.get(key)) for key, column in _SETTING_TIMES.get(content_type, {}).items()}


def _content_setting_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One row per object under ``exceptions.<type>``; anything that is not an object there is no row (ADR-0158)."""
    exceptions = _expect(_get(document, "profile.content_settings.exceptions"), dict, "profile.content_settings.exceptions")
    row_id = 0
    for content_type, entries in (exceptions or {}).items():
        if not isinstance(entries, dict):
            continue
        for key, entry in entries.items():
            if not isinstance(entry, dict):
                continue
            primary, comma, secondary = key.partition(",")
            lifetime = _lifetime(entry.get("lifetime"))
            yield _emit(
                read,
                entry,
                row_id,
                values={
                    "setting": _dump_exact(entry["setting"]) if entry.get("setting") is not None else None,
                    "content_type": content_type,
                    "primary_pattern": primary,
                    "secondary_pattern": secondary if comma else None,
                    "lifetime": lifetime,
                },
                times=_setting_times(content_type, entry),
                consumed=("setting", "lifetime") if lifetime is not None else ("setting",),
            )
            row_id += 1


def _permission_action_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One row per object in the arrays under ``permission_actions.<type>`` (ADR-0158)."""
    actions = _expect(_get(document, "profile.content_settings.permission_actions"), dict, "profile.content_settings.permission_actions")
    row_id = 0
    for content_type, items in (actions or {}).items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                yield _emit(read, item, row_id, values={"content_type": content_type})
                row_id += 1


# ----------------------------------------------------------------------
# chromium_profiles
# ----------------------------------------------------------------------


def _profile_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    cache = _expect(_get(document, "profile.info_cache"), dict, "profile.info_cache")
    if cache is None:
        return
    last_used = _get(document, "profile.last_used")
    for row_id, (key, entry) in enumerate(cache.items()):
        if not isinstance(entry, dict):
            continue
        yield _emit(read, entry, row_id, values={"is_last_used": int(key == last_used)}, profile=key)


# ----------------------------------------------------------------------
# Firefox
# ----------------------------------------------------------------------


def _decrypted_logins(read: Read, login: dict[str, Any]) -> dict[str, object]:
    """The decrypted username and password of one ``logins.json`` entry; a value that does not open is reported and left null (10.11)."""
    decryptor = read.decryptor
    if not isinstance(decryptor, FirefoxDecryptor):
        return {}
    values: dict[str, object] = {}
    unverified: list[bool] = []
    for key, column in FIREFOX_LOGIN_COLUMNS:
        held = login.get(key)
        if not isinstance(held, str):
            continue
        outcome = decryptor.decrypt(held, read.source.profile)
        values[column] = outcome.text
        if outcome.text is not None:
            unverified.append(outcome.unverified_key)
        note_failure(read.notes, outcome, read.source)
    if unverified:
        # 1: opened with a key the secrets gave and nothing authenticated; 0: with the key key4.db's password-check verified (ADR-0128).
        values["decrypted_with_unverified_key"] = int(any(unverified))
    return values


def _list_rows(read: Read, document: dict[str, Any], key: str) -> Iterator[dict[str, Any]]:
    items = _expect(document.get(key), list, key)
    if items is None:
        return
    for row_id, item in enumerate(items):
        if isinstance(item, dict):
            yield _emit(read, item, row_id, values=_decrypted_logins(read, item) if read.capability.capability == "firefox_logins" else None)


def _tab_entry(tab: dict[str, Any]) -> dict[str, object]:
    """The ``url`` and ``title`` of the entry the tab was showing (``entries[index - 1]``; ``index`` starts at 1)."""
    entries, index = tab.get("entries"), tab.get("index")
    if not isinstance(entries, list) or isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= len(entries):
        return {}
    entry = entries[index - 1]
    return entry if isinstance(entry, dict) else {}


def _session_row(read: Read, row_id: int, tab: dict[str, Any], flags: tuple[int, int, int, int], closed_at: object) -> dict[str, Any]:
    window_index, window_closed, tab_index, tab_closed = flags
    shown = _tab_entry(tab)
    entries = tab.get("entries")
    history = (
        [{"url": item.get("url"), "title": item.get("title")} for item in entries if isinstance(item, dict)] if isinstance(entries, list) else None
    )
    return _emit(
        read,
        tab,
        row_id,
        values={
            "window_index": window_index,
            "window_closed": window_closed,
            "tab_index": tab_index,
            "tab_closed": tab_closed,
            "url": shown.get("url"),
            "title": shown.get("title"),
            "entries": history,
        },
        times={"closed_at": closed_at},
        consumed=_SESSION_CONSUMED,
    )


def _session_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    windows = [(window, 0) for window in _expect(document.get("windows"), list, "windows") or [] if isinstance(window, dict)]
    windows += [(window, 1) for window in _expect(document.get("_closedWindows"), list, "_closedWindows") or [] if isinstance(window, dict)]
    row_id = 0
    for window_index, (window, window_closed) in enumerate(windows):
        window_closed_at = window.get("closedAt") if window_closed else None
        for tab_index, tab in enumerate(_expect(window.get("tabs"), list, "tabs") or []):
            if isinstance(tab, dict):
                yield _session_row(read, row_id, tab, (window_index, window_closed, tab_index, 0), window_closed_at)
                row_id += 1
        for tab_index, closed in enumerate(_expect(window.get("_closedTabs"), list, "_closedTabs") or []):
            state = closed.get("state") if isinstance(closed, dict) else None
            if isinstance(state, dict):
                yield _session_row(read, row_id, state, (window_index, window_closed, tab_index, 1), closed.get("closedAt"))
                row_id += 1


def _session_file_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The one row of a session file: the values of its ``session`` object, which the tab rows leave out (10.11「Firefoxのセッションのファイル」)."""
    session = _expect(document.get("session"), dict, "session")
    yield _emit(read, {"session": session} if session is not None else {}, 0)


# ----------------------------------------------------------------------
# chromium_transport_security
# ----------------------------------------------------------------------

#: The Expect-CT values of an entry, which a version 1 entry keeps in an ``expect_ct`` object and a version 2 item at its top level.
_EXPECT_CT_KEYS = ("expect_ct_observed", "expect_ct_expiry", "expect_ct_enforce", "expect_ct_report_uri")
#: The network isolation key: ``nik`` before Chrome 108 or so, ``nak`` after.
_NETWORK_KEYS = ("nak", "nik")


def _network_key(item: dict[str, Any]) -> tuple[object, str | None]:
    """The value of the network key of an Expect-CT entry and the key it was under; ``nak`` wins when both are there."""
    chosen = next((key for key in _NETWORK_KEYS if key in item), None)
    return (item[chosen], chosen) if chosen is not None else (None, None)


def _items(document: dict[str, Any], key: str) -> Iterator[dict[str, Any]]:
    for item in _expect(document.get(key), list, key) or []:
        if isinstance(item, dict):
            yield item


def _legacy_row(read: Read, key: str, entry: dict[str, Any], row_id: int) -> dict[str, Any]:
    """A version 1 entry: the STS and pinning values at its top level and the Expect-CT values in an ``expect_ct`` object."""
    values: dict[str, object] = {"record_kind": "legacy", "host_hash": key}
    obj = {name: value for name, value in entry.items() if name != "expect_ct"}
    nested = entry.get("expect_ct")
    if isinstance(nested, dict):
        values.update({name: nested.get(name) for name in _EXPECT_CT_KEYS})
        values["network_anonymization_key"], chosen = _network_key(nested)
        known = (*_EXPECT_CT_KEYS, chosen)
        # The keys of the object that are not Expect-CT's own stay visible under their path.
        obj.update({f"expect_ct.{name}": value for name, value in nested.items() if name not in known})
    elif nested is not None:
        obj["expect_ct"] = nested
    return _emit(read, obj, row_id, values=values)


def _transport_security_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One row per entry: the ``sts`` and ``expect_ct`` items of a version 2 file, or the keys of a version 1 file (ADR-0145)."""
    row_id = 0
    if "version" in document:
        version = document["version"]
        if isinstance(version, bool) or version != 2:  # noqa: PLR2004 -- the only format version read
            msg = f"version {_dump(version)} is not 2, the only version read"
            raise _StructureError(msg)
        for item in _items(document, "sts"):
            yield _emit(read, item, row_id, values={"record_kind": "sts"})
            row_id += 1
        for item in _items(document, "expect_ct"):
            network, chosen = _network_key(item)
            yield _emit(
                read,
                item,
                row_id,
                values={"record_kind": "expect_ct", "network_anonymization_key": network},
                consumed=(chosen,) if chosen else (),
            )
            row_id += 1
        return
    for key, entry in document.items():
        if isinstance(entry, dict):
            yield _legacy_row(read, key, entry, row_id)
            row_id += 1


def _disabled_host_rows(read: Read, document: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One row per string of ``disabledHosts``; an element that is not a string is no row (ADR-0159).

    A fractional or exponent number is parsed as a ``str`` subclass (``JsonNumber``), so it is told from a string here.
    """
    hosts = _expect(document.get("disabledHosts"), list, "disabledHosts")
    for row_id, host in enumerate(hosts or []):
        if isinstance(host, str) and not isinstance(host, JsonNumber):
            yield _emit(read, {}, row_id, values={"hostname": host})


_ROW_READERS: dict[str, Callable[[Read, dict[str, Any]], Iterator[dict[str, Any]]]] = {
    "chromium_bookmarks": _bookmark_rows,
    "chromium_content_settings": _content_setting_rows,
    "chromium_extensions": _extension_rows,
    "chromium_permission_actions": _permission_action_rows,
    "chromium_profiles": _profile_rows,
    "chromium_transport_security": _transport_security_rows,
    "firefox_disabled_hosts": _disabled_host_rows,
    "firefox_logins": lambda read, document: _list_rows(read, document, "logins"),
    "firefox_extensions": lambda read, document: _list_rows(read, document, "addons"),
    "firefox_sessions": _session_rows,
    "firefox_session_files": _session_file_rows,
}


def json_rows(read: Read) -> list[dict[str, Any]]:
    """The rows of a JSON or mozlz4 file for ``read.capability``.

    A file that cannot be read, or whose containers are not the ones the capability reads, gives none and
    ``W_BROWSER_JSON_INVALID``. The rows of a file are made before any is handed on, so a file is read whole or not at all.
    """
    if read.capability.capability == BOOKMARKS and read.source.path.name.startswith(ENCRYPTED_PREFIX):
        document = _encrypted_bookmark_document(read)
    else:
        document = read_document(read.source.path, read.source.relative, read.notes, compressed=read.capability.format == "mozlz4")
    if document is None:
        return []
    try:
        return list(_ROW_READERS[read.capability.capability](read, document))
    except _StructureError as error:
        read.notes.add(W_JSON_INVALID, str(error), read.source.relative)
        return []


__all__ = ["json_rows", "read_document"]
