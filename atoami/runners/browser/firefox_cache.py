# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Firefox cache capability of the browser runners: one row per entry file of ``cache2`` (ADR-0102).

An entry file is the data, then the metadata (a hash, the hashes of the data's 256 KiB chunks, a header, the key and ``name\\0value\\0``
elements), then a trailer that says where the metadata starts (``netwerk/cache2/CacheFileMetadata.cpp``, mozilla-firefox/firefox commit
``89415c1695a2dce8bac4ede24d1e095ec49a725d``). The key is parsed as ``KeyParser`` in ``CacheFileUtils.cpp`` does. The data is not stored: its size and
SHA-256 are, and the entry file itself is where it can be read.

Docs: docs/design/10-normalized-schema.md 10.11「Firefoxのキャッシュ」.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from atoami.runners.browser.rows import W_CACHE_INVALID, Fields, Read, fill_time, shape

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_CHUNK_SIZE = 256 * 1024
_HASH_CHUNK = 1 << 20
_WORD = 4
_VERSION_TRAILER = 4  # the version that adds a second trailer word and the encryption flag
_ENCRYPTED = 0x80000000
_BLOCK_OVERHEAD = 12 + 16  # the nonce and the tag AES-GCM adds to each encrypted chunk (``CacheCrypto::kBlockOverhead``)
_NO_EXPIRATION = 0xFFFFFFFF
_HEADER_WORDS = {1: 7, 2: 8, 3: 8, 4: 8}
_MAX_METADATA = 4 * 1024 * 1024
_HASH_NAME = re.compile(r"[0-9A-F]{40}")
_TRASH = re.compile(r"trash\d+")
_MAX_STATUS_DIGITS = 9


class Invalid(Exception):  # noqa: N818 -- the reason an entry file is no entry
    """A file that is no cache entry: the message is the reason."""


@dataclass(slots=True)
class Header:
    version: int
    fetch_count: int
    last_fetched: int
    last_modified: int
    frecency: int
    expiration: int
    key_size: int
    flags: int | None


@dataclass(slots=True)
class Entry:
    """What an entry file holds: the metadata, or only its data size for an encrypted one."""

    data_size: int
    encrypted: bool = False
    header: Header | None = None
    key: bytes = b""
    elements: list[tuple[bytes, bytes]] = field(default_factory=list)


def _read(handle: BinaryIO, offset: int, length: int) -> bytes:
    handle.seek(offset)
    data = handle.read(length)
    if len(data) != length:
        msg = "is shorter than its own size"
        raise Invalid(msg)
    return data


def _trailer(handle: BinaryIO, size: int) -> tuple[int, bool, int]:
    """The logical data size, whether the entry is encrypted and how many bytes the trailer takes."""
    if size < _WORD:
        msg = "is shorter than its trailer"
        raise Invalid(msg)
    last = struct.unpack(">I", _read(handle, size - _WORD, _WORD))[0]
    if size >= 2 * _WORD and struct.unpack(">I", _read(handle, size - 2 * _WORD, _WORD))[0] == _VERSION_TRAILER:
        return last & ~_ENCRYPTED, bool(last & _ENCRYPTED), 2 * _WORD
    return last, False, _WORD


def _header(metadata: bytes, offset: int) -> tuple[Header, int]:
    if offset + _WORD > len(metadata):
        msg = "has a metadata too short to hold its header"
        raise Invalid(msg)
    version = struct.unpack_from(">I", metadata, offset)[0]
    words = _HEADER_WORDS.get(version)
    if words is None:
        msg = f"has the metadata version {version}, which is not 1 to 4"
        raise Invalid(msg)
    if offset + words * _WORD > len(metadata):
        msg = "has a metadata too short to hold its header"
        raise Invalid(msg)
    values = struct.unpack_from(f">{words}I", metadata, offset)
    header = Header(values[0], values[1], values[2], values[3], values[4], values[5], values[6], values[7] if words > 7 else None)  # noqa: PLR2004
    return header, offset + words * _WORD


def _elements(raw: bytes) -> list[tuple[bytes, bytes]]:
    """``name\\0value\\0`` pairs to the end of the metadata; an odd count or a missing terminator is no element list."""
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        msg = "has elements that are not null-terminated"
        raise Invalid(msg)
    parts = raw[:-1].split(b"\0")
    if len(parts) % 2:
        msg = "has an element without a value"
        raise Invalid(msg)
    return list(zip(parts[0::2], parts[1::2], strict=True))


def read_entry(handle: BinaryIO, size: int) -> Entry:
    """The entry in a file of ``size`` bytes; raises :class:`Invalid` for a file that is none."""
    logical, encrypted, trailer = _trailer(handle, size)
    end = size - trailer
    if end < 0:
        msg = "is shorter than its trailer"
        raise Invalid(msg)
    if encrypted:
        # The data is in encrypted chunks and the encrypted metadata block follows it: neither is read, but both must be in the file.
        if logical + -(-logical // _CHUNK_SIZE) * _BLOCK_OVERHEAD + _BLOCK_OVERHEAD > end:  # the data's chunks, then at least a nonce and a tag
            msg = "has a metadata offset outside the file"
            raise Invalid(msg)
        return Entry(logical, encrypted=True)
    if logical > end:
        msg = "has a metadata offset outside the file"
        raise Invalid(msg)
    if end - logical > _MAX_METADATA:
        msg = "has a metadata larger than Firefox allows"
        raise Invalid(msg)
    metadata = _read(handle, logical, end - logical)
    chunks = -(-logical // _CHUNK_SIZE)
    header, key_at = _header(metadata, _WORD + 2 * chunks)
    elements_at = key_at + header.key_size + 1
    if elements_at > len(metadata) or metadata[elements_at - 1] != 0:
        msg = "has a key that runs outside its metadata or is not null-terminated"
        raise Invalid(msg)
    return Entry(logical, header=header, key=metadata[key_at : key_at + header.key_size], elements=_elements(metadata[elements_at:]))


def data_sha256(handle: BinaryIO, length: int) -> str:
    """The SHA-256 of the first ``length`` bytes of the file."""
    digest = hashlib.sha256()
    handle.seek(0)
    remaining = length
    while remaining:
        chunk = handle.read(min(_HASH_CHUNK, remaining))
        if not chunk:
            msg = "is shorter than its data"
            raise Invalid(msg)
        digest.update(chunk)
        remaining -= len(chunk)
    return digest.hexdigest()


# ----------------------------------------------------------------------
# The key
# ----------------------------------------------------------------------


@dataclass(slots=True)
class Key:
    url: str
    anonymous: bool = False
    private: bool = False
    origin_attributes: str | None = None
    id_enhance: str | None = None


def _value(text: str, position: int) -> tuple[str, int] | None:
    """A tag's value up to the comma that ends it (``,,`` stands for a comma in the value); None at the end of the key."""
    if position >= len(text):
        return None
    out: list[str] = []
    while position < len(text):
        char = text[position]
        if char != ",":
            out.append(char)
            position += 1
        elif text[position + 1 : position + 2] == ",":
            out.append(",")
            position += 2
        else:
            return "".join(out), position
    return None


_VALUELESS = frozenset("apb")


def _apply(key: Key, tag: str, value: str | None) -> bool:
    """Record a tag in the key; False for a tag whose value is not what the tag allows."""
    if tag == "a":
        key.anonymous = True
    elif tag == "p":
        key.private = True
    elif tag == "O":
        key.origin_attributes = value
    elif tag == "~":
        key.id_enhance = value
    elif tag == "i":
        return (value or "").isascii() and (value or "").isdigit()
    return True


def parse_key(text: str) -> Key | None:
    """The tags and the URL of a key as ``KeyParser`` reads them; None when the key does not read."""
    key = Key("")
    position, last = 0, ""
    while position < len(text):
        tag = text[position]
        position += 1
        if not " " <= tag <= "\x7f" or not (last < tag or tag == ":"):
            return None
        last = tag
        if tag == ":":
            key.url = text[position:]
            return key
        value = None
        if tag not in _VALUELESS:
            found = _value(text, position)
            if found is None:
                return None
            value, position = found
        if not _apply(key, tag, value) or text[position : position + 1] != ",":
            return None
        position += 1
    return key


# ----------------------------------------------------------------------
# The index
# ----------------------------------------------------------------------

_INDEX_VERSION = 0x0D
_INDEX_HEADER = 20  # the version, the time, the dirty flag, the amount written and the encryption flag, each four bytes
_RECORD = struct.Struct(">20sIQIIBI")
_HASH_SIZE = 4
_REMOVED, _DIRTY, _FRESH = 0x20000000, 0x10000000, 0x08000000
_DIRTY_OFFSET, _ENCRYPTED_OFFSET = 8, 16


@dataclass(slots=True)
class IndexRecord:
    last_fetched: int
    fetch_count: int
    frecency: int
    content_type: int
    flags: int


def _records(data: bytes, start: int) -> list[tuple[str, IndexRecord]]:
    """The 45-byte records from ``start`` to the 4-byte hash that ends the file, in order, each with the capital hexadecimal of its SHA-1."""
    records: list[tuple[str, IndexRecord]] = []
    for position in range(start, len(data) - _HASH_SIZE, _RECORD.size):
        digest, frecency, _, last_fetched, fetch_count, content_type, flags = _RECORD.unpack_from(data, position)
        records.append((digest.hex().upper(), IndexRecord(last_fetched, fetch_count, frecency, content_type, flags)))
    return records


def _file_bytes(path: Path, artifact: Path) -> bytes | None:
    """The bytes of a file of the artifact; None when it is absent or a link out of the artifact."""
    if not path.is_file() or not path.resolve().is_relative_to(artifact):
        return None
    return path.read_bytes()


def _index_header_ok(data: bytes, report: Callable[[str], None]) -> bool:
    """Whether ``data`` is an index of the version and form this reads (a version Firefox would rebuild and an encrypted one are not)."""
    if len(data) < _WORD:
        report("index is shorter than its version")
        return False
    if struct.unpack_from(">I", data)[0] != _INDEX_VERSION:
        return False
    if len(data) >= _INDEX_HEADER and struct.unpack_from(">I", data, _ENCRYPTED_OFFSET)[0]:
        return False
    if len(data) < _INDEX_HEADER + _HASH_SIZE or (len(data) - _INDEX_HEADER - _HASH_SIZE) % _RECORD.size:
        report("index has a size that is not a header, whole records and a hash")
        return False
    return True


def read_index(cache2: Path, artifact: Path, report: Callable[[str], None]) -> dict[str, IndexRecord | None]:
    """The statistics of ``cache2/index`` with ``index.log`` applied; empty when there are none to use (reported if it is a failure)."""
    try:
        data = _file_bytes(cache2 / "index", artifact)
    except OSError as error:
        report(f"index cannot be read: {error.strerror or 'read failed'}")
        return {}
    if data is None or not _index_header_ok(data, report):
        return {}
    records: dict[str, IndexRecord | None] = dict(_records(data, _INDEX_HEADER))
    if struct.unpack_from(">I", data, _DIRTY_OFFSET)[0] == 0:
        records.update(_journal(cache2, artifact, report))
    return records


def _journal(cache2: Path, artifact: Path, report: Callable[[str], None]) -> dict[str, IndexRecord | None]:
    """The changes in ``index.log``; none when it is absent or cannot be used as a whole."""
    try:
        data = _file_bytes(cache2 / "index.log", artifact)
    except OSError as error:
        report(f"index.log cannot be read: {error.strerror or 'read failed'}")
        return {}
    if data is None:
        return {}
    if len(data) < _HASH_SIZE or (len(data) - _HASH_SIZE) % _RECORD.size:
        report("index.log has a size that is not whole records and a hash")
        return {}
    records = _records(data, 0)
    if any(record.flags & (_DIRTY | _FRESH) for _, record in records):  # every record counts, also one a later record of its hash replaces
        report("index.log holds a record that is dirty or fresh")
        return {}
    return {name: (None if record.flags & _REMOVED else record) for name, record in records}


# ----------------------------------------------------------------------
# Rows
# ----------------------------------------------------------------------


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.hex()


def _response(fields: Fields, head: str) -> None:
    lines = head.split("\r\n")
    status = lines[0].split()
    if len(status) >= 2 and status[1].isascii() and status[1].isdigit() and len(status[1]) <= _MAX_STATUS_DIGITS:  # noqa: PLR2004
        fields.values["http_status_code"] = int(status[1])
    wanted = {"content-type": "content_type", "content-encoding": "content_encoding", "content-length": "content_length"}
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        column = wanted.get(name.strip().lower())
        if colon and column is not None and column not in fields.values:
            fields.values[column] = value.strip()


def _metadata_fields(read: Read, fields: Fields, entry: Entry) -> bool:
    """The columns of an entry's key, header and elements; False when the key does not read."""
    assert entry.header is not None  # noqa: S101 -- an unencrypted entry has its header
    header = entry.header
    try:
        text = entry.key.decode("utf-8")
    except UnicodeDecodeError:
        fields.values["raw_key"] = entry.key.hex()
        text = None
    if text is not None:
        fields.values["cache_key"] = text
        key = parse_key(text)
        if key is None:
            return False
        fields.values.update(
            url=key.url,
            anonymous=int(key.anonymous),
            private_browsing=int(key.private),
            origin_attributes=key.origin_attributes,
            id_enhance=key.id_enhance,
        )
    fields.values.update(cache_version=header.version, fetch_count=header.fetch_count, frecency=header.frecency, entry_flags=header.flags)
    columns = {column.name: column for column in read.capability.columns}
    for name, value in (("last_fetched", header.last_fetched), ("last_modified", header.last_modified), ("expiration_time", header.expiration)):
        if value != _NO_EXPIRATION or name != "expiration_time":
            fill_time(fields, columns[name], value)
    elements = {_text(name): _text(value) for name, value in entry.elements}
    if entry.elements:
        fields.values["elements"] = json.dumps(elements, ensure_ascii=False, separators=(",", ":"))
    if "request-method" in elements:
        fields.values["request_method"] = elements["request-method"]
    if "response-head" in elements:
        fields.values["response_head"] = elements["response-head"]
        _response(fields, elements["response-head"])
    return True


def _entry_files(cache2: Path, report: Callable[[str], None]) -> Iterator[tuple[str, Path]]:
    """The files of ``entries``, ``doomed`` and every ``trash<n>`` (and below it), each with the name of the directory it is in.

    A directory that cannot be listed is reported and the rest is still read; an absent one is nothing to report.
    """
    try:
        directories = sorted(path for path in cache2.iterdir() if path.is_dir())
    except OSError as error:
        report(f"{cache2.name} cannot be listed: {error.strerror or 'read failed'}")
        return
    for directory in directories:
        if directory.name not in ("entries", "doomed") and not _TRASH.fullmatch(directory.name):
            continue

        def failed(error: OSError) -> None:
            report(f"{directory.name} cannot be listed: {error.strerror or 'read failed'}")  # noqa: B023 -- called while this directory is walked

        for current, subdirectories, names in os.walk(directory, onerror=failed):
            subdirectories.sort()
            for name in sorted(names):
                path = Path(current) / name
                try:
                    is_file = path.is_file()
                except OSError as error:
                    report(f"{name} cannot be checked: {error.strerror or 'read failed'}")
                    continue
                if is_file:
                    yield directory.name, path


def firefox_cache_rows(read: Read) -> Iterator[dict[str, Any]]:
    """The rows of the entry files of the ``cache2`` directory ``read.source``."""
    source = read.source
    artifact = source.artifact.resolve()
    row_id = 0

    def listing_failed(what: str) -> None:
        read.notes.add(W_CACHE_INVALID, what, source.relative)

    index = read_index(source.path, artifact, listing_failed)
    for location, path in _entry_files(source.path, listing_failed):
        try:
            inside = path.resolve().is_relative_to(artifact)
        except OSError as error:
            listing_failed(f"{path.name} cannot be checked: {error.strerror or 'read failed'}")
            continue
        if not inside:
            continue  # a link out of the artifact is not read
        relative = f"{source.relative}/{path.relative_to(source.path).as_posix()}"
        file_read = Read(read.capability, dataclasses.replace(source, path=path, relative=relative), read.notes)
        fields = Fields()
        fields.values["location"] = location
        record = None
        if _HASH_NAME.fullmatch(path.name):
            fields.values["entry_hash"] = path.name
            record = index.get(path.name) if location == "entries" else None
        try:
            with path.open("rb") as handle:
                _entry_fields(file_read, handle, path.stat().st_size, fields, record)
        except (Invalid, OSError) as error:
            reason = str(error) if isinstance(error, Invalid) else (error.strerror or "cannot be read")
            read.notes.add(W_CACHE_INVALID, f"{path.name} {reason}", relative)
            fields = Fields()
            fields.values.update(location=location, record_kind="other")
            if _HASH_NAME.fullmatch(path.name):
                fields.values["entry_hash"] = path.name
        yield shape(file_read, row_id, None, fields)
        row_id += 1


def _index_fields(read: Read, fields: Fields, record: IndexRecord) -> None:
    fields.values.update(
        index_fetch_count=record.fetch_count, index_frecency=record.frecency, index_content_type=record.content_type, index_flags=record.flags
    )
    column = next(column for column in read.capability.columns if column.name == "index_last_fetched")
    fill_time(fields, column, record.last_fetched)


def _entry_fields(read: Read, handle: BinaryIO, size: int, fields: Fields, record: IndexRecord | None) -> None:
    entry = read_entry(handle, size)
    if entry.encrypted:
        fields.values.update(record_kind="encrypted", data_size=entry.data_size)
        return
    if not _metadata_fields(read, fields, entry):
        msg = "has a key that does not read"
        raise Invalid(msg)
    fields.values.update(record_kind="entry", data_size=entry.data_size, data_sha256=data_sha256(handle, entry.data_size))
    if record is not None:
        _index_fields(read, fields, record)
