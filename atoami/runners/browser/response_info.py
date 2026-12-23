# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``HttpResponseInfo`` that is stream 0 of a Chromium HTTP cache entry, read without Chromium (ADR-0101).

The reader follows ``HttpResponseInfo::InitFromPickle`` (``net/http/http_response_info.cc``, commit
``c395e00902199ca565d42f97edfb8fd7dfc41dd6``) field by field over a ``base::Pickle``: a 4-byte payload size, then values each padded to
four bytes. A value that cannot be read stops the reading; what was read before it is kept (``Info.complete`` is False).

Docs: docs/design/10-normalized-schema.md 10.11「Chromiumのキャッシュ」.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field

_VERSION_MASK, _VERSION = 0xFF, 3
_HAS_CERT, _HAS_SECURITY_BITS, _HAS_CERT_STATUS, _HAS_VARY_DATA = 1 << 8, 1 << 9, 1 << 10, 1 << 11
_HAS_SSL_STATUS, _HAS_ALPN, _HAS_CONNECTION_INFO, _HAS_SCTS = 1 << 16, 1 << 17, 1 << 18, 1 << 20
_HAS_KEY_EXCHANGE, _HAS_STALENESS, _HAS_PEER_SIGNATURE, _HAS_DNS_ALIASES = 1 << 22, 1 << 24, 1 << 25, 1 << 27
_BROWSER_RUN_ID, _HAS_EXTRA_FLAGS = 1 << 30, 1 << 31
_EXTRA_PROXY_CHAIN, _EXTRA_ORIGINAL_TIME, _EXTRA_ENCODED_SIZE, _EXTRA_ZSTD_SIZE = 1 << 1, 1 << 2, 1 << 3, 1 << 4
_MD5_SIZE, _SHA256_SIZE = 16, 32
_VARY_HASH_SHA256, _VARY_HASH_MD5 = 1, 0
_ALIGNMENT = 4
_MAX_STATUS_DIGITS = 9


#: ``int`` as a type: ``_Pickle.int`` hides the builtin inside the class body.
_Int = int


class _Truncated(Exception):  # noqa: N818 -- the pickle ends or holds what InitFromPickle refuses
    pass


class _NotTyped(_Truncated):
    """The Vary data starts with a number that is no hash type: it is not the typed form (it may be the bare MD5 of 2018)."""


class _Pickle:
    """``base::PickleIterator`` over the payload of a pickle: every read is padded to four bytes."""

    def __init__(self, data: bytes) -> None:
        if len(data) < _ALIGNMENT:
            raise _Truncated
        (size,) = struct.unpack_from("<I", data)
        if size > len(data) - _ALIGNMENT:
            raise _Truncated
        self.data = data[_ALIGNMENT : _ALIGNMENT + size]
        self.position = 0

    def take(self, length: int) -> bytes:
        padded = -(-length // _ALIGNMENT) * _ALIGNMENT
        if length < 0 or self.position + padded > len(self.data):
            raise _Truncated
        raw = self.data[self.position : self.position + length]
        self.position += padded
        return raw

    def int(self) -> int:
        return struct.unpack("<i", self.take(4))[0]

    def uint32(self) -> _Int:
        return struct.unpack("<I", self.take(4))[0]

    def uint16(self) -> _Int:
        return struct.unpack("<H", self.take(2))[0]

    def int64(self) -> _Int:
        return struct.unpack("<q", self.take(8))[0]

    def length(self) -> _Int:
        number = self.int()
        if number < 0:
            raise _Truncated
        return number

    def string(self) -> bytes:
        return self.take(self.length())

    @property
    def consumed(self) -> bool:
        """Whether every byte of the payload has been read."""
        return self.position == len(self.data)


@dataclass(slots=True)
class Info:
    """What was read of a response info: the columns, and whether the whole pickle was read."""

    values: dict[str, object] = field(default_factory=dict)
    times: dict[str, int] = field(default_factory=dict)
    complete: bool = False
    #: Whether the flags say the pickle holds Vary data, the one field whose form changed over the years.
    has_vary: bool = False
    #: Whether the Vary data does not begin with a hash type (it may be the bare MD5 of 2018).
    vary_failed: bool = False
    #: Whether the whole payload was read, none of it left over.
    consumed: bool = False


def _headers(info: Info, raw: bytes) -> None:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    lines = text.split("\0")
    status = lines[0].split()
    if len(status) < 2 or not status[0].upper().startswith("HTTP/") or not status[1].isascii() or not status[1].isdigit():  # noqa: PLR2004
        raise _Truncated  # Chromium refuses a response that has no status code
    if len(status[1]) > _MAX_STATUS_DIGITS:
        raise _Truncated  # not a status code, and not a number a column of INTEGER holds
    info.values["http_status_code"] = int(status[1])
    info.values["response_headers"] = text.replace("\0", "\n")
    wanted = {"content-type": "content_type", "content-encoding": "content_encoding", "content-length": "content_length"}
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        column = wanted.get(name.strip().lower())
        if colon and column is not None and column not in info.values:
            info.values[column] = value.strip()


def _vary(pickle: _Pickle, *, bare: bool) -> None:
    """The Vary data: a hash type and the hash or, in the form Chromium wrote in 2018 (``bare``), the 16 bytes of an MD5 alone."""
    if bare:
        pickle.take(_MD5_SIZE)
        return
    size = {_VARY_HASH_SHA256: _SHA256_SIZE, _VARY_HASH_MD5: _MD5_SIZE}.get(kind := pickle.int())
    if size is None:
        raise _NotTyped(kind)
    pickle.take(size)


def _certificates(info: Info, pickle: _Pickle) -> None:
    info.values["certificate_sha256"] = [hashlib.sha256(pickle.string()).hexdigest() for _ in range(pickle.length())]


def _scts(pickle: _Pickle) -> None:
    for _ in range(pickle.length()):
        pickle.int()  # version
        pickle.string()  # log id
        pickle.int64()  # timestamp
        pickle.string()  # extensions
        pickle.int()  # hash algorithm
        pickle.int()  # signature algorithm
        pickle.string()  # signature
        pickle.int()  # origin
        pickle.string()  # log description
        pickle.uint16()  # status


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _read(info: Info, pickle: _Pickle, *, bare_vary: bool) -> None:
    flags = pickle.int()
    extra = pickle.int() if flags & _HAS_EXTRA_FLAGS else 0
    info.values["response_info_flags"] = flags & 0xFFFFFFFF
    if flags & _VERSION_MASK != _VERSION:
        raise _Truncated
    info.times["request_time"] = pickle.int64()
    info.times["response_time"] = pickle.int64()
    if extra & _EXTRA_ORIGINAL_TIME:
        info.times["original_response_time"] = pickle.int64()
    _headers(info, pickle.string())
    info.has_vary = bool(flags & _HAS_VARY_DATA)
    _connection(info, pickle, flags, bare_vary=bare_vary)
    _after_connection(info, pickle, flags)
    if extra & _EXTRA_PROXY_CHAIN:
        pickle.int()
        for _ in range(pickle.length()):
            pickle.int()
            pickle.string()
    if extra & _EXTRA_ENCODED_SIZE:
        pickle.int64()
    if extra & _EXTRA_ZSTD_SIZE and pickle.int64() < 0:
        raise _Truncated


def _connection(info: Info, pickle: _Pickle, flags: int, *, bare_vary: bool) -> None:
    """The certificate chain, its status, the security bits, the SSL connection status, the SCTs, the Vary data, the server's address."""
    if flags & _HAS_CERT:
        _certificates(info, pickle)
    if flags & _HAS_CERT_STATUS:
        info.values["cert_status"] = pickle.uint32()
    if flags & _HAS_SECURITY_BITS:
        pickle.int()
    if flags & _HAS_SSL_STATUS:
        info.values["ssl_connection_status"] = pickle.int()
    if flags & _HAS_SCTS:
        _scts(pickle)
    if flags & _HAS_VARY_DATA:
        try:
            _vary(pickle, bare=bare_vary)
        except _NotTyped:
            info.vary_failed = True
            raise
    info.values["socket_address"] = _text(pickle.string())
    info.values["socket_port"] = pickle.uint16()


def _after_connection(info: Info, pickle: _Pickle, flags: int) -> None:
    """ALPN, the connection kind, the key exchange group, the staleness, the signature algorithm, the DNS aliases, the run id."""
    if flags & _HAS_ALPN:
        info.values["alpn_protocol"] = _text(pickle.string())
    if flags & _HAS_CONNECTION_INFO:
        info.values["connection_info"] = pickle.int()
    if flags & _HAS_KEY_EXCHANGE:
        pickle.int()
    if flags & _HAS_STALENESS:
        pickle.int64()
    if flags & _HAS_PEER_SIGNATURE:
        pickle.int()
    if flags & _HAS_DNS_ALIASES:
        info.values["dns_aliases"] = [_text(pickle.string()) for _ in range(pickle.length())]
    if flags & _BROWSER_RUN_ID:
        pickle.int64()


def _attempt(data: bytes, *, bare_vary: bool) -> Info:
    info = Info()
    try:
        pickle = _Pickle(data)
        _read(info, pickle, bare_vary=bare_vary)
    except (_Truncated, struct.error):
        return info
    info.complete = True
    info.consumed = pickle.consumed
    return info


def parse(data: bytes) -> Info:
    """The response info in ``data`` (stream 0): the columns read, and ``complete`` when the whole pickle was read.

    The Vary data is a hash type and a hash. When it begins with something that is no hash type it may be the bare MD5 of 2018, and the
    pickle is read again so; a retry that reads to the end is taken, and one that stops is taken only if the typed reading could not
    pass the Vary data at all. When the typed reading passed it (or its hash was cut off), the bare form is taken only if it then reads
    complete and to the very end: a retry that leaves bytes over, or reads a misaligned tail, would only invent values.
    """
    info = _attempt(data, bare_vary=False)
    if info.complete or not info.has_vary:
        return info
    older = _attempt(data, bare_vary=True)
    if older.complete and older.consumed:
        return older
    return older if info.vary_failed and not older.complete else info
