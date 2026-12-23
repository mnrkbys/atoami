# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Naming the hashed hosts of a ``TransportSecurity`` file (ADR-0145).

Chromium stores each host as ``base64(SHA-256(DNS wire format of the lowercased name))``, which cannot be reversed; a name can only be
hashed and compared. The candidate names are the hosts the same profile's ``History`` and ``Cookies`` mention, filtered by the rule
Chromium itself applies before it hashes a name, so a hash that matches names its host for certain.

Docs: docs/design/10-normalized-schema.md 10.11「ChromiumのHSTSの記録」.
"""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import urlsplit

#: What Chromium refuses to hash (``net/dns/dns_names_util.cc``, ``IsValidDnsName``-style limits).
MAX_LABEL_LENGTH = 63
MAX_NAME_LENGTH = 254
_LABEL_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_")
_ALPHANUMERIC = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def candidate_name(name: str) -> str | None:
    """``name`` as Chromium would hash it, or None when Chromium would not hash it.

    A name with a non-ASCII character is refused before anything else: Chromium lowercases ASCII only, whereas ``str.lower`` turns
    the Kelvin sign U+212A into ``k`` and would give a host the profile never mentions.

    The name is lowercased and one trailing ``.`` is dropped (Chromium reads ``example.com.`` as ``example.com``). It is refused when a
    label is empty or longer than 63 characters, when the whole name is longer than 254 characters, when it has a character other
    than a lowercase letter, a digit, ``-`` or ``_``, when a label starts with anything else, or when the last label does not
    start with a letter or a digit.
    """
    if not name.isascii():
        return None
    lowered = name.lower()
    stripped = lowered.removesuffix(".")
    if not stripped or len(stripped) > MAX_NAME_LENGTH:
        return None
    labels = stripped.split(".")
    for label in labels:
        if not label or len(label) > MAX_LABEL_LENGTH or not set(label) <= _LABEL_CHARACTERS:
            return None
    return stripped if labels[-1][0] in _ALPHANUMERIC else None


def host_hash(name: str) -> str:
    """The ``host`` of a ``TransportSecurity`` entry for ``name`` (a name ``candidate_name`` accepted): padded standard base64 of the SHA-256."""
    wire = b"".join(bytes([len(label)]) + label.encode("ascii") for label in name.split(".")) + b"\x00"
    return base64.b64encode(hashlib.sha256(wire).digest()).decode("ascii")


def url_host(url: str) -> str | None:
    """The host of a URL of the history exactly as written (no lowercasing, which would hide a non-ASCII character); None when it has none."""
    try:
        netloc = urlsplit(url).netloc
    except ValueError:
        return None
    host = netloc.rpartition("@")[2]
    # A bracketed host is an IPv6 address, which has no hashed name; ``candidate_name`` refuses its characters.
    return (host.partition("]")[0] + "]" if host.startswith("[") else host.partition(":")[0]) or None


def cookie_host(host_key: str) -> str:
    """The host a cookie's ``host_key`` names: a domain cookie's leading ``.`` is not part of the name."""
    return host_key.removeprefix(".")
