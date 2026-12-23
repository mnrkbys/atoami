# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""A synthetic Firefox ``key4.db`` and NSS-encrypted values for tests/test_firefox_nss.py (BRW-053).

Builds the PBES2/PBKDF2 ASN.1 structures and the SQLite tables ``dissect.target``'s own
``decrypt_master_key``/``decrypt_value`` read, using ``asn1crypto`` (the same library that reader uses) to encode
them. Every password and key here is made up.
"""

from __future__ import annotations

import base64
import hashlib
import sqlite3
from hashlib import pbkdf2_hmac
from pathlib import Path

from asn1crypto import algos, core
from Crypto.Cipher import AES, DES3
from Crypto.Util.Padding import pad
from dissect.target.plugins.apps.browser.firefox import CKA_ID

PASSWORD_CHECK = b"password-check\x02\x02"


def _der_sequence(*children: bytes) -> bytes:
    """A minimal DER SEQUENCE of already-encoded children (short and long tag/length forms)."""
    body = b"".join(children)
    if len(body) < 0x80:  # noqa: PLR2004 -- DER's own short/long length-form boundary
        length = bytes([len(body)])
    else:
        length_bytes = len(body).to_bytes((len(body).bit_length() + 7) // 8, "big")
        length = bytes([0x80 | len(length_bytes)]) + length_bytes
    return b"\x30" + length + body


def pbes2_item(
    payload: bytes, primary_password: bytes, global_salt: bytes, *, entry_salt: bytes = b"\x55" * 32, iterations: int = 10_000, padded: bool = True
) -> bytes:
    """A ``metadata``/``nssPrivate`` blob value: ``_decrypt_master_key`` recovers ``payload`` from it.

    Mirrors ``_decrypt_master_key_pbes2`` exactly: the AES-256-CBC key is PBKDF2-HMAC-SHA256 of SHA-1(global salt +
    primary password) with ``entry_salt``, and the IV it decrypts with is the DER encoding of a 14-byte stored IV
    (a two-byte OCTET STRING tag+length prepended) -- a real quirk of how Firefox stores it, not this fixture's own.

    ``padded`` is ``True`` for the master key (the reader removes PKCS7 padding after decrypting it) and must be
    ``False`` for the ``password-check`` value, which NSS writes as exactly one already-complete 16-byte block
    (``payload`` must then be 16 bytes) -- the reader compares that block raw, without unpadding it.
    """
    if not padded and len(payload) != 16:  # noqa: PLR2004 -- one AES block, by the password-check format itself
        msg = "an unpadded item must be exactly one 16-byte block"
        raise ValueError(msg)
    stretched = hashlib.sha1(global_salt + primary_password).digest()  # noqa: S324 -- the NSS key-stretching format
    key = pbkdf2_hmac("sha256", stretched, entry_salt, iterations, dklen=32)
    stored_iv = b"\x11" * 14
    iv = b"\x04\x0e" + stored_iv
    cleartext = payload if not padded else pad(payload, 16)
    ciphertext = AES.new(key, AES.MODE_CBC, iv).encrypt(cleartext)

    kdf = algos.KdfAlgorithm(
        {
            "algorithm": "pbkdf2",
            "parameters": algos.Pbkdf2Params(
                {
                    "salt": algos.Pbkdf2Salt(name="specified", value=core.OctetString(entry_salt)),
                    "iteration_count": iterations,
                    "key_length": 32,
                    "prf": algos.HmacAlgorithm({"algorithm": "sha256"}),
                }
            ),
        }
    )
    encryption_scheme = algos.EncryptionAlgorithm({"algorithm": "aes256_cbc", "parameters": core.OctetString(stored_iv)})
    pbes2 = algos.EncryptionAlgorithm(
        {"algorithm": "pbes2", "parameters": algos.Pbes2Params({"key_derivation_func": kdf, "encryption_scheme": encryption_scheme})}
    )
    return _der_sequence(pbes2.dump(), core.OctetString(ciphertext).dump())


def nss_cbc_value(plaintext: bytes, key: bytes, *, iv: bytes = b"\x22" * 16) -> str:
    """A ``logins.json`` ``encryptedUsername``/``encryptedPassword`` value: ``decrypt_value`` recovers ``plaintext`` (base64-encoded)."""
    ciphertext = AES.new(key, AES.MODE_CBC, iv).encrypt(pad(plaintext, 16))
    structure = _der_sequence(
        core.OctetString(CKA_ID).dump(),
        _der_sequence(core.OctetString(b"\x00").dump(), core.OctetString(iv).dump()),
        core.OctetString(ciphertext).dump(),
    )
    return base64.b64encode(structure).decode("ascii")


def nss_3des_value(plaintext: bytes, key: bytes, *, iv: bytes = b"\x22" * 8) -> str:
    """The same for the older 3DES-CBC layout (an 8-byte IV and a 24-byte key)."""
    ciphertext = DES3.new(key, DES3.MODE_CBC, iv).encrypt(pad(plaintext, 8))
    structure = _der_sequence(
        core.OctetString(CKA_ID).dump(),
        _der_sequence(core.OctetString(b"\x00").dump(), core.OctetString(iv).dump()),
        core.OctetString(ciphertext).dump(),
    )
    return base64.b64encode(structure).decode("ascii")


def key4_db(path: Path, primary_password: str, master_key: bytes, *, global_salt: bytes = b"\x99" * 20) -> None:
    """A ``key4.db`` whose ``decrypt_master_key(path, primary_password.encode())`` recovers ``master_key``."""
    password_check = pbes2_item(PASSWORD_CHECK, primary_password.encode("utf-8"), global_salt, padded=False)
    wrapped_master_key = pbes2_item(master_key, primary_password.encode("utf-8"), global_salt)
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE metadata (id TEXT, item1 BLOB, item2 BLOB)")
        connection.execute("INSERT INTO metadata VALUES ('password', ?, ?)", (global_salt, password_check))
        connection.execute("CREATE TABLE nssPrivate (a11 BLOB, a102 BLOB)")
        connection.execute("INSERT INTO nssPrivate VALUES (?, ?)", (wrapped_master_key, CKA_ID))
        connection.commit()
    finally:
        connection.close()
