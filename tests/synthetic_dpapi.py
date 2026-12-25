# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Synthetic Windows DPAPI master-key files and blobs for tests/test_windows_dpapi.py (BRW-053).

Builds the exact structures ``dissect.target``'s ``MasterKeyFile``/``Blob`` readers expect, by calling the same
key-derivation functions those readers use (``pbkdf2``, ``dpapi_hmac``, ``crypt_session_key_type2``,
``CipherAlgorithm.derive_key``) in the forward direction, so a fixture a reader cannot open is a bug in this
file, not a mismatch between two independent implementations. Every secret here is made up.
"""

from __future__ import annotations

import hashlib
import struct
from uuid import UUID, uuid4

from Crypto.Cipher import AES
from Crypto.Hash import MD4
from dissect.target.plugins.os.windows.dpapi.crypto import (
    CipherAlgorithm,
    HashAlgorithm,
    crypt_session_key_type2,
    derive_password_hash,
    dpapi_hmac,
    pbkdf2,
)
from dissect.target.plugins.os.windows.dpapi.master_key import c_master_key

AES256 = CipherAlgorithm.from_name("AES-256")
SHA1 = HashAlgorithm.from_name("sha1")
SHA512 = HashAlgorithm.from_name("sha512")
#: The rounds a master key of these files is derived with. The reader takes the number from the file, and dissect's PBKDF2 is pure Python, so one
#: round keeps the tests quick; the number Windows really writes is in :data:`WINDOWS_PBKDF2_ITERATIONS`, which one test uses.
PBKDF2_ITERATIONS = 1
WINDOWS_PBKDF2_ITERATIONS = 4000


def _pkcs_pad(data: bytes, block_length: int) -> bytes:
    pad_length = block_length - (len(data) % block_length) or block_length
    return data + bytes([pad_length]) * pad_length


def master_key_file(
    key: bytes,
    decryption_key: bytes,
    *,
    guid: str | None = None,
    hash_algorithm: HashAlgorithm = SHA512,
    cipher_algorithm: CipherAlgorithm = AES256,
    iterations: int = PBKDF2_ITERATIONS,
) -> tuple[str, bytes]:
    """A master-key file whose ``MasterKeyFile.decrypt_with_key(decryption_key)`` recovers ``key`` (64 bytes).

    Returns the GUID (as ``MasterKeyFile`` and ``Blob`` name it) and the file's bytes.
    """
    guid = guid or str(uuid4())
    salt = b"\x11" * 16
    hmac_salt = b"\x22" * 16
    hmac_value = dpapi_hmac(decryption_key, hmac_salt, key, hash_algorithm)
    plain = hmac_salt + hmac_value + key
    derived = pbkdf2(decryption_key, salt, cipher_algorithm.key_length + cipher_algorithm.iv_length, iterations, hash_algorithm.name)
    cipher_key, iv = derived[: cipher_algorithm.key_length], derived[cipher_algorithm.key_length :]
    ciphertext = AES.new(cipher_key, AES.MODE_CBC, iv).encrypt(plain)
    body = (
        c_master_key.MasterKey(
            dwVersion=2, pSalt=salt, dwPBKDF2IterationCount=iterations, HMACAlgId=hash_algorithm.id, CryptAlgId=cipher_algorithm.id
        ).dumps()
        + ciphertext
    )
    header = c_master_key.MasterKeyFileHeader(
        dwVersion=2,
        dwReserved1=0,
        dwReserved2=0,
        szGuid=guid,
        dwUnused1=0,
        dwUnused2=0,
        dwPolicy=0,
        qwUserKeySize=len(body),
        qwLocalEncKeySize=0,
        qwLocalKeySize=0,
        qwDomainKeySize=0,
    ).dumps()
    return guid, header + body


def dpapi_blob(
    plaintext: bytes,
    master_key: bytes,
    *,
    guid: str,
    entropy: bytes | None = None,
    hash_algorithm: HashAlgorithm = SHA1,
    cipher_algorithm: CipherAlgorithm = AES256,
) -> bytes:
    """A DPAPI blob that ``Blob.decrypt(master_key, entropy=entropy)`` opens to ``plaintext``, naming ``guid`` as its master key."""
    salt = b"\x33" * 16
    session_key = crypt_session_key_type2(master_key, salt, hash_algorithm, entropy=entropy)
    cipher_key = cipher_algorithm.derive_key(session_key, hash_algorithm)[: cipher_algorithm.key_length]
    cipher_text = AES.new(cipher_key, AES.MODE_CBC, iv=bytes(cipher_algorithm.iv_length)).encrypt(_pkcs_pad(plaintext, cipher_algorithm.block_length))
    hmac_field = b"\x44" * hash_algorithm.digest_length
    sign_length = hash_algorithm.digest_length

    def _assemble(sign: bytes) -> bytes:
        return (
            struct.pack("<I", 1)
            + bytes(16)
            + struct.pack("<I", 1)
            + UUID(guid).bytes_le
            + struct.pack("<I", 0)
            + struct.pack("<I", 0)
            + struct.pack("<I", cipher_algorithm.id)
            + struct.pack("<I", cipher_algorithm.key_length * 8)
            + struct.pack("<I", len(salt))
            + salt
            + struct.pack("<I", 0)
            + struct.pack("<I", hash_algorithm.id)
            + struct.pack("<I", hash_algorithm.digest_length * 8)
            + struct.pack("<I", len(hmac_field))
            + hmac_field
            + struct.pack("<I", len(cipher_text))
            + cipher_text
            + struct.pack("<I", sign_length)
            + sign
        )

    unsigned = _assemble(bytes(sign_length))
    # The reader signs everything from mkVersion through cipherText: the dwVersion+provider header and the
    # final signLength+sign are excluded (dissect.target's Blob.blob, which this mirrors).
    signed_region = unsigned[20 : -(4 + sign_length)]
    sign = crypt_session_key_type2(master_key, hmac_field, hash_algorithm, entropy=entropy, verify_blob=signed_region)
    return _assemble(sign)


def malformed_dpapi_blob(guid: str, *, hash_algorithm: HashAlgorithm = SHA1, cipher_algorithm: CipherAlgorithm = AES256) -> bytes:
    """A structurally valid DPAPI blob that ``Blob()`` parses, but whose cipher text is not a block-size multiple.

    ``Blob.decrypt`` raises reading this (AES-CBC needs block-aligned data) rather than authenticating or failing
    cleanly -- a scanner that visits several such files must not let this exception abort the rest of them.
    """
    salt, hmac_field = b"\x33" * 16, b"\x44" * hash_algorithm.digest_length
    cipher_text = b"\x00" * (cipher_algorithm.block_length + 1)  # one byte past a block boundary
    sign = b"\x00" * hash_algorithm.digest_length
    return (
        struct.pack("<I", 1)
        + bytes(16)
        + struct.pack("<I", 1)
        + UUID(guid).bytes_le
        + struct.pack("<I", 0)
        + struct.pack("<I", 0)
        + struct.pack("<I", cipher_algorithm.id)
        + struct.pack("<I", cipher_algorithm.key_length * 8)
        + struct.pack("<I", len(salt))
        + salt
        + struct.pack("<I", 0)
        + struct.pack("<I", hash_algorithm.id)
        + struct.pack("<I", hash_algorithm.digest_length * 8)
        + struct.pack("<I", len(hmac_field))
        + hmac_field
        + struct.pack("<I", len(cipher_text))
        + cipher_text
        + struct.pack("<I", len(sign))
        + sign
    )


def password_key(sid: str, password: str) -> bytes:
    """What ``MasterKeyFile.decrypt_with_password`` derives from a password and SID, for building a master key that password opens."""
    return derive_password_hash(hashlib.sha1(password.encode("utf-16-le")).digest(), sid)  # noqa: S324 -- the DPAPI password-derivation format


def nt_hash(password: str) -> bytes:
    """The NT hash (MD4) of a UTF-16LE password, from the library's own MD4 so the OpenSSL build does not matter."""
    return MD4.new(password.encode("utf-16-le")).digest()  # noqa: S303 -- the NT hash is MD4


def domain_key(sid: str, password_hash: bytes) -> bytes:
    """The key of a Windows 10 and later domain account: the NT hash through PBKDF2-HMAC-SHA256 with the SID (10000 rounds, then 1, 16 bytes)."""
    salt = sid.encode("utf-16-le")
    first = hashlib.pbkdf2_hmac("sha256", password_hash, salt, 10000)
    return derive_password_hash(hashlib.pbkdf2_hmac("sha256", first, salt, 1)[:16], sid)


def hash_key(sid: str, password_sha1: bytes) -> bytes:
    """What ``MasterKeyFile.decrypt_with_hash`` derives from a password's SHA-1 and SID."""
    return derive_password_hash(password_sha1, sid)


# ----------------------------------------------------------------------
# SYSTEM/SECURITY: the boot key, the LSA key and the DPAPI_SYSTEM secret
# ----------------------------------------------------------------------

#: The fixed table ``windows_dpapi.boot_key`` de-permutes the four LSA class names with.
_SYSKEY_PERMUTATION = (0x8, 0x5, 0x4, 0x2, 0xB, 0x9, 0xD, 0x3, 0x0, 0x6, 0x1, 0xC, 0xE, 0xA, 0xF, 0x7)


def syskey_class_names(boot_key: bytes) -> dict[str, str]:
    """The four LSA subkeys' class names (``JD``, ``Skew1``, ``GBG``, ``Data``) that de-permute to ``boot_key`` (16 bytes)."""
    inverse = [0] * 16
    for position, source in enumerate(_SYSKEY_PERMUTATION):
        inverse[source] = position
    scrambled = bytes(boot_key[inverse[position]] for position in range(16)).hex()
    return {"JD": scrambled[0:8], "Skew1": scrambled[8:16], "GBG": scrambled[16:24], "Data": scrambled[24:32]}


def _encrypt_lsa_plaintext(wrapping_key: bytes, plain: bytes, *, salt: bytes) -> bytes:
    """The ``windows_dpapi._decrypt_lsa_aes`` registry value whose cleartext (padded to a block multiple) is ``plain``."""
    digest = hashlib.sha256(wrapping_key)
    for _ in range(1000):
        digest.update(salt)
    aes_key = digest.digest()
    padded = plain + bytes((-len(plain)) % 16)
    ciphertext = AES.new(aes_key, AES.MODE_ECB).encrypt(padded)
    return bytes(28) + salt + ciphertext


def pol_ek_list_bytes(boot_key: bytes, lsa_key: bytes, *, salt: bytes = b"\x99" * 32) -> bytes:
    """The default value of the ``Policy\\PolEKList`` key: ``windows_dpapi._lsa_key`` recovers ``lsa_key`` (32 bytes) from it with ``boot_key``.

    Shaped like the real structure: a 68-byte header (the generic ``LSA_SECRET_BLOB`` header plus the PolEKList-specific
    one this project does not otherwise parse) before the key, matching the offset ``windows_dpapi.py`` reads.
    """
    return _encrypt_lsa_plaintext(boot_key, bytes(68) + lsa_key, salt=salt)


def lsa_secret_bytes(wrapping_key: bytes, secret: bytes, *, salt: bytes = b"\x99" * 32) -> bytes:
    """An ordinary LSA secret's ``CurrVal`` value (``DPAPI_SYSTEM`` included): ``windows_dpapi`` recovers ``secret`` from it.

    Shaped as the real ``LSA_SECRET_BLOB`` the format wraps an ordinary secret in: a little-endian length, 12 unused
    bytes, then the secret itself.
    """
    blob = struct.pack("<I", len(secret)) + bytes(12) + secret
    return _encrypt_lsa_plaintext(wrapping_key, blob, salt=salt)


def cred_system_bytes(machine_key: bytes, user_key: bytes) -> bytes:
    """The ``CredSystem`` payload (``dwRevision`` + 20-byte machine key + 20-byte user key) the ``DPAPI_SYSTEM`` secret decrypts to."""
    return struct.pack("<I", 1) + machine_key[:20].ljust(20, b"\x00") + user_key[:20].ljust(20, b"\x00")


# ----------------------------------------------------------------------
# A Local Service CNG key file (ADR-0120 flag 3's KSP key)
# ----------------------------------------------------------------------

_BCRYPT_KEY_DATA_MAGIC = 0x4D42444B


def bcrypt_key_data_blob(ksp_key: bytes) -> bytes:
    """A ``BCRYPT_KEY_DATA_BLOB`` (the ``KDBM`` magic, version 1, then the raw key) that ``windows_dpapi._bcrypt_key_data`` reads back to ``ksp_key``."""
    return struct.pack("<III", _BCRYPT_KEY_DATA_MAGIC, 1, len(ksp_key)) + ksp_key


def cng_key_file(
    private_key_blob: bytes, *, name: bytes = b"K\x00e\x00y\x00", public_properties: bytes = b"", private_properties: bytes = b"", version: int = 1
) -> bytes:
    """A CNG key file (``KULL_M_KEY_CNG_BLOB``): ``windows_dpapi._cng_private_key_blob`` recovers ``private_key_blob`` from it."""
    header = struct.pack("<7I16s", version, 0, len(name), 1, len(public_properties), len(private_properties), len(private_key_blob), bytes(16))
    return header + name + public_properties + private_properties + private_key_blob
