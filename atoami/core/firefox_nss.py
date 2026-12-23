# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Firefox ``key4.db`` master-key derivation and NSS value decryption (ADR-0120).

Thin, fail-closed wrappers around ``dissect.target``'s own ``decrypt_master_key``/``decrypt_value``: that module
already reads the NSS master key from ``key4.db`` (validating it against the stored ``password-check`` secret) and
decrypts a ``logins.json`` value by its ASN.1-described algorithm, with authenticated padding. Nothing here
re-implements that parsing; this only turns its exceptions into ``None`` and keeps the primary password and the
derived key out of anything but the caller's own memory (docs/design/07-job-scheduler.md「ブラウザ復号素材の構築」).
"""

from __future__ import annotations

from base64 import b64decode
from typing import TYPE_CHECKING

from asn1crypto import core
from dissect.target.plugins.apps.browser.firefox import decrypt_master_key, decrypt_value

if TYPE_CHECKING:
    from pathlib import Path


def firefox_master_key(key4_path: Path, primary_password: str) -> bytes | None:
    """The NSS master key of ``key4.db``; ``None`` when the file is absent, unreadable, or the password does not check out.

    An empty ``primary_password`` is a real primary password (no primary password set), not an omission.
    """
    try:
        return decrypt_master_key(key4_path, primary_password.encode("utf-8"))
    except Exception:  # noqa: BLE001 -- a malformed key4.db (a missing table or row) is "no key", not a crash
        return None


#: The IV length of the AES-GCM layout and of the ``v10`` prefix that carries it: ``dissect.target`` opens it with ``decrypt`` and never
#: checks a tag, so whatever its padding allows would be stored as plaintext. It is not read (ADR-0120).
_GCM_IV_SIZE = 12
_V10_PREFIX = b"v10"


def is_supported_value_format(ciphertext: str) -> bool:
    """``False`` for a value in the unauthenticated AES-GCM layout; every other value, a malformed one included, is left to ``decrypt_firefox_value``.

    The supported layouts are the ASN.1 ones with AES-CBC or 3DES, whose padding is checked.
    """
    try:
        buf = b64decode(ciphertext)
        if buf.startswith(_V10_PREFIX):
            return False
        return len(core.load(buf)[1][1].native) != _GCM_IV_SIZE
    except Exception:  # noqa: BLE001 -- a value this cannot even parse is refused by decrypt_firefox_value
        return True


def decrypt_firefox_value(ciphertext: str, key: bytes) -> bytes | None:
    """The clear bytes of one ``logins.json`` ``encryptedUsername``/``encryptedPassword`` value; ``None`` when it does not authenticate.

    A value in the AES-GCM layout is never opened (:func:`is_supported_value_format`): its tag would not be checked.
    """
    if not is_supported_value_format(ciphertext):
        return None
    try:
        return decrypt_value(ciphertext, key)
    except Exception:  # noqa: BLE001 -- structurally valid but wrong-shaped DER is "no value", not a crash
        return None
