# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Offline Windows DPAPI and Chromium ``v10`` key derivation from a ``windows_dpapi_dir`` (ADR-0120).

Everything here runs against the files of the acquired volume alone: the SYSTEM and SECURITY hives give the
SYSTEM-scope DPAPI master key through the ``DPAPI_SYSTEM`` LSA secret, and a user's own Protect directory gives
their master key through the investigator-supplied password or its SHA-1. Both feed ``dissect.target``'s
``MasterKeyFile``/``Blob`` (the DPAPI master-key and blob format readers) -- this module derives the two keys
those need and does not re-implement blob or master-key parsing. Nothing derived here is written anywhere but
the caller's own memory (docs/design/07-job-scheduler.md「ブラウザ復号素材の構築」).

The SYSKEY/LSA-key/``DPAPI_SYSTEM`` steps are the standard, long-published offline technique for reading a Windows
host's own secrets from its hives (the same one Microsoft's own tools and every major open-source DFIR project use);
nothing below calls out to the acquired system or a live Windows API.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import struct
from base64 import b64decode
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from Crypto.Cipher import AES, ChaCha20_Poly1305
from Crypto.Hash import MD4
from dissect.target.plugins.os.windows.dpapi.blob import Blob, c_blob
from dissect.target.plugins.os.windows.dpapi.crypto import derive_password_hash
from dissect.target.plugins.os.windows.dpapi.master_key import CredSystem, MasterKeyFile
from yarp import Registry, RegistryFile

from atoami.core import yarp_key_names  # noqa: F401 -- yarp's key names without its recursion (ADR-0241)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from yarp.Registry import RegistryKey

#: The old single log and the two of the new format, in the order ``RegistryHive.recover_auto`` takes them (as ``host_values`` and ``ShellBagRunner`` pass them).
_LOG_SUFFIXES = (".LOG", ".LOG1", ".LOG2")
#: ``HKLM\SYSTEM\CurrentControlSet\Control\Lsa\<name>``'s class name holds one nibble-scrambled piece of the boot
#: key each, in this order; the bytes are then permuted by a fixed, publicly documented table.
_SYSKEY_CLASSES = ("JD", "Skew1", "GBG", "Data")
_SYSKEY_PERMUTATION = (0x8, 0x5, 0x4, 0x2, 0xB, 0x9, 0xD, 0x3, 0x0, 0x6, 0x1, 0xC, 0xE, 0xA, 0xF, 0x7)
#: Chromium's prefix on ``Local State``'s ``os_crypt.encrypted_key`` before the DPAPI blob (``os_crypt_win.cc``).
_DPAPI_KEY_PREFIX = b"DPAPI"
_V10_PREFIX = b"v10"
_GCM_NONCE_SIZE, _GCM_TAG_SIZE = 12, 16
#: ADR-0120 fixes the browser's AES key at 256 bits; a 16- or 24-byte key is otherwise valid to AES-GCM, so the
#: length is checked explicitly rather than left to the cipher to accept a weaker key that authenticates.
_V10_KEY_SIZE = 32
#: Windows normally stores a GUID file name with braces; a Protect directory's does not.
_GUID_HEX_LENGTH = 32
#: PolEKList/secret ciphertexts below this many bytes cannot hold the fixed salt and header this format needs.
_LSA_SECRET_MIN_SIZE = 60
#: Where the 32-byte LSA key sits inside a decrypted ``PolEKList`` (the generic ``LSA_SECRET_BLOB`` header, 16 bytes,
#: followed by a PolEKList-specific 52-byte header), on Windows Vista and newer (same offset dissect.target's own
#: ``lsa.py`` uses; Fortra Impacket's ``secretsdump.py`` documents the same ``LSA_SECRET_BLOB``/``LSA_SECRET`` shapes).
_LSA_KEY_OFFSET, _LSA_KEY_SIZE = 68, 32
#: The generic ``LSA_SECRET_BLOB`` header an ordinary decrypted secret (``DPAPI_SYSTEM`` included) starts with:
#: a little-endian length, then 12 unused bytes, then the secret's own bytes (``Length`` of them).
_SECRET_BLOB_HEADER = 16
_SECRET_BLOB_LENGTH_SIZE = 4
#: A decrypted DPAPI_SYSTEM secret shorter than this cannot hold CredSystem's two 20-byte keys.
_CRED_SYSTEM_MIN_SIZE = 40


def _control_set(system_root: RegistryKey) -> RegistryKey | None:
    """``CurrentControlSet``, resolved from ``Select\\Current``; ``None`` when either is missing, unreadable or not a number."""
    select = system_root.subkey("Select")
    if select is None:
        return None
    current = select.value("Current")
    if current is None:
        return None
    try:
        control_set_number = int(current.data())
    except (TypeError, ValueError):
        return None
    return system_root.subkey(f"ControlSet{control_set_number:03d}")


def boot_key(system_root: RegistryKey) -> bytes | None:
    """The 16-byte SYSKEY (boot key), assembled from the class names of four fixed LSA subkeys and de-permuted.

    ``None`` when ``CurrentControlSet`` or any of the four subkeys or their class name is missing: the hive this
    run was given does not have what a Windows SYSTEM hive carries.
    """
    control_set = _control_set(system_root)
    if control_set is None:
        return None
    control = control_set.subkey("Control")
    lsa = None if control is None else control.subkey("Lsa")
    if lsa is None:
        return None
    pieces: list[str] = []
    for name in _SYSKEY_CLASSES:
        subkey = lsa.subkey(name)
        class_name = None if subkey is None else subkey.classname()
        if class_name is None:
            return None
        pieces.append(class_name)
    try:
        scrambled = bytes.fromhex("".join(pieces))
    except ValueError:
        return None
    if len(scrambled) != len(_SYSKEY_PERMUTATION):
        return None
    return bytes(scrambled[index] for index in _SYSKEY_PERMUTATION)


def _lsa_key(security_root: RegistryKey, boot_key_value: bytes) -> bytes | None:
    """The 32-byte LSA key, decrypted from ``Policy\\PolEKList`` with the boot key (Windows Vista and newer only).

    ``PolEKList`` is a key of its own whose default value holds the ciphertext, like ``Secrets\\<name>\\CurrVal`` (seen on real
    SECURITY hives of Windows 10 images).
    """
    policy = security_root.subkey("Policy")
    ek_list = None if policy is None else policy.subkey("PolEKList")
    enc_key_list = None if ek_list is None else ek_list.value("")
    if enc_key_list is None:
        return None
    decrypted = _decrypt_lsa_aes(bytes(enc_key_list.data()), boot_key_value)
    if decrypted is None or len(decrypted) < _LSA_KEY_OFFSET + _LSA_KEY_SIZE:
        return None
    return decrypted[_LSA_KEY_OFFSET : _LSA_KEY_OFFSET + _LSA_KEY_SIZE]


def _secret_blob_payload(decrypted: bytes) -> bytes | None:
    """The ``Secret`` bytes of a decrypted ``LSA_SECRET_BLOB`` (a little-endian length, 12 unused bytes, then that many bytes).

    ``None`` when the buffer is too short for the header or the length it names does not fit what follows: a
    decryption under the wrong key produces exactly this kind of nonsense, which is "no secret", not a crash.
    """
    if len(decrypted) < _SECRET_BLOB_HEADER:
        return None
    length = int.from_bytes(decrypted[:_SECRET_BLOB_LENGTH_SIZE], "little")
    payload = decrypted[_SECRET_BLOB_HEADER : _SECRET_BLOB_HEADER + length]
    return payload if len(payload) == length else None


def _decrypt_lsa_aes(data: bytes, key: bytes) -> bytes | None:
    """AES with a key stretched by repeated SHA-256 over the blob's own salt, as modern Windows encrypts ``PolEKList`` and secrets.

    Returns the whole cleartext, still shaped as the registry value's format has it (an ``LSA_SECRET_BLOB`` for an ordinary
    secret, a larger PolEKList-specific structure for the key list); callers unwrap what they need from it. Too short or
    empty input is not a secret this format can hold.
    """
    if len(data) < _LSA_SECRET_MIN_SIZE:
        return None
    digest = hashlib.sha256(key)
    for _ in range(1000):
        digest.update(data[28:60])
    aes_key = digest.digest()
    ciphertext = data[60:]
    return b"".join(
        AES.new(aes_key, AES.MODE_CBC, iv=b"\x00" * 16).decrypt(ciphertext[offset : offset + 16].ljust(16, b"\x00"))
        for offset in range(0, len(ciphertext), 16)
    )


def dpapi_system_secret(system_root: RegistryKey, security_root: RegistryKey) -> CredSystem | None:
    """The ``DPAPI_SYSTEM`` LSA secret's machine and user keys, or ``None`` when any step along the way fails.

    Every step is tried in order (boot key, LSA key, the secret itself); any one being unreadable or not decrypting
    makes the whole derivation unavailable -- there is no partial key to fall back to.
    """
    key = boot_key(system_root)
    if key is None:
        return None
    lsa_key = _lsa_key(security_root, key)
    if lsa_key is None:
        return None
    policy = security_root.subkey("Policy")
    secrets = None if policy is None else policy.subkey("Secrets")
    dpapi = None if secrets is None else secrets.subkey("DPAPI_SYSTEM")
    curr_val = None if dpapi is None else dpapi.subkey("CurrVal")
    enc_secret = None if curr_val is None else curr_val.value("")
    if enc_secret is None:
        return None
    decrypted = _decrypt_lsa_aes(bytes(enc_secret.data()), lsa_key)
    payload = None if decrypted is None else _secret_blob_payload(decrypted)
    if payload is None or len(payload) < _CRED_SYSTEM_MIN_SIZE:
        return None
    try:
        return CredSystem(payload)
    except Exception:  # noqa: BLE001 -- a malformed secret is "no key", not a crash
        return None


def is_inside(path: Path, root: Path) -> bool:
    """Whether ``path`` stays inside ``root`` once every link in it is followed; a link out of the artifact is not evidence."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _open_hive(hive_path: Path, root: Path) -> Registry.RegistryHive | None:
    """A hive read in process, with its ``.LOG1``/``.LOG2`` beside it replayed when present; ``None`` when it cannot be read at all.

    A hive or log that is a link out of ``root`` is not read.
    """
    if not is_inside(hive_path, root):
        return None
    try:
        data = hive_path.read_bytes()
        hive = Registry.RegistryHive(io.BytesIO(data))
    except OSError:
        return None
    except RegistryFile.RegistryException:
        return None
    logs = [hive_path.with_name(hive_path.name + suffix) for suffix in _LOG_SUFFIXES]
    log_data = [io.BytesIO(log.read_bytes()) if log.is_file() and is_inside(log, root) else None for log in logs]
    if any(log_data):
        try:
            hive.recover_auto(*log_data)
        except (RegistryFile.RegistryException, OSError):
            try:
                hive = Registry.RegistryHive(io.BytesIO(data))
            except (RegistryFile.RegistryException, OSError):
                return None
    return hive


def system_credentials(dpapi_dir: Path) -> CredSystem | None:
    """The ``DPAPI_SYSTEM`` secret of this ``windows_dpapi_dir``, or ``None`` when SYSTEM/SECURITY are absent or it cannot be derived."""
    system_hive = _open_hive(dpapi_dir / "Windows" / "System32" / "config" / "SYSTEM", dpapi_dir)
    security_hive = _open_hive(dpapi_dir / "Windows" / "System32" / "config" / "SECURITY", dpapi_dir)
    if system_hive is None or security_hive is None:
        return None
    try:
        return dpapi_system_secret(system_hive.root_key(), security_hive.root_key())
    except (RegistryFile.RegistryException, struct.error, ValueError):
        # A key the walk cannot read (a key name yarp rejects among them, ADR-0241) gives no secret, as a hive that cannot be opened does.
        return None


def _is_guid_name(name: str) -> bool:
    return len(name.replace("-", "")) == _GUID_HEX_LENGTH and all(char in "0123456789abcdefABCDEF-" for char in name)


def _master_key_files(directory: Path, root: Path) -> Iterable[tuple[str, Path]]:
    """Every file below ``directory`` whose name is a master-key GUID, in a stable (sorted) order; a link out of ``root`` is skipped."""
    if not directory.is_dir() or not is_inside(directory, root):
        return
    for path in sorted(directory.rglob("*")):
        if path.is_file() and _is_guid_name(path.name) and is_inside(path, root):
            yield path.name.lower(), path


@dataclass(frozen=True, slots=True, repr=False)
class RawMasterKey:
    """A master key given in the secrets file (ADR-0128): the 64-byte key or its SHA-1, which opens a blob alike.

    Nothing checks it when it is taken; a DPAPI blob's signature does when the blob is opened with it.
    """

    key: bytes
    decrypted: bool = True

    def __repr__(self) -> str:
        return "RawMasterKey(...)"


#: Master keys by GUID, derived (``MasterKeyFile``) or given (:class:`RawMasterKey`).
MasterKeys = Mapping[str, MasterKeyFile | RawMasterKey]


def with_given_master_keys(derived: MasterKeys, given: Mapping[str, bytes]) -> dict[str, MasterKeyFile | RawMasterKey]:
    """The derived master keys and the given ones; for a GUID in both, the derived one (its HMAC was checked) is used."""
    return {**{guid: RawMasterKey(key) for guid, key in given.items()}, **derived}


def _load_master_key(path: Path) -> MasterKeyFile | None:
    try:
        with path.open("rb") as handle:
            return MasterKeyFile(handle)
    except Exception:  # noqa: BLE001 -- a file that is not a master-key file is simply not one
        return None


def system_master_keys(dpapi_dir: Path, credentials: CredSystem) -> dict[str, MasterKeyFile]:
    """Every SYSTEM-scope master key under ``Windows/System32/Microsoft/Protect/S-1-5-18`` this derives, by GUID (lowercase)."""
    keys: dict[str, MasterKeyFile] = {}
    for guid, path in _master_key_files(dpapi_dir / "Windows" / "System32" / "Microsoft" / "Protect" / "S-1-5-18", dpapi_dir):
        master_key = _load_master_key(path)
        if master_key is None:
            continue
        if any(master_key.decrypt_with_key(candidate) for candidate in (credentials.machine_key, credentials.user_key)):
            keys[guid] = master_key
    return keys


_DOMAIN_ROUNDS = 10000
_DOMAIN_KEY_LENGTH = 16


def _nt_hash(password_utf16: bytes) -> bytes:
    """The NT hash (MD4) of a UTF-16LE password; OpenSSL 3 may not offer MD4, so the library's own is the fallback."""
    try:
        return hashlib.new("md4", password_utf16).digest()  # noqa: S324 -- the NT hash is MD4
    except ValueError:
        return MD4.new(password_utf16).digest()  # noqa: S303 -- the NT hash is MD4


def _domain_hash(nt_hash: bytes, sid: str) -> bytes:
    """What a Windows 10 and later domain account makes of the NT hash: PBKDF2-HMAC-SHA256 with the SID, 10000 rounds, then 1, the first 16 bytes."""
    salt = sid.encode("utf-16-le")
    first = hashlib.pbkdf2_hmac("sha256", nt_hash, salt, _DOMAIN_ROUNDS)
    return hashlib.pbkdf2_hmac("sha256", first, salt, 1)[:_DOMAIN_KEY_LENGTH]


def _candidate_keys(sid: str, *, password: str | None, password_sha1: str | None, password_nt_hash: str | None) -> list[bytes]:
    """The keys a user's secret can make for a master key, in the order they are tried (ADR-0127).

    ``password`` gives SHA-1 (a local account), the NT hash (an older domain account) and the NT hash through PBKDF2 (a Windows 10 and later domain
    account); ``password_sha1`` only SHA-1; ``password_nt_hash`` the NT hash and the PBKDF2 of it. Whether the account is local or domain is in
    neither the secrets nor the evidence, so none is assumed. A hash that is not hexadecimal makes no key.
    """
    keys: list[bytes] = []
    if password_sha1 is not None:
        with contextlib.suppress(ValueError):  # a value that is not hexadecimal makes no key
            keys.append(derive_password_hash(bytes.fromhex(password_sha1), sid))
    if password is not None:
        raw = password.encode("utf-16-le")
        nt_hash = _nt_hash(raw)
        keys += [
            derive_password_hash(hashlib.sha1(raw).digest(), sid),  # noqa: S324 -- the DPAPI derivation uses SHA-1
            derive_password_hash(nt_hash, sid),
            derive_password_hash(_domain_hash(nt_hash, sid), sid),
        ]
    if password_nt_hash is not None:
        try:
            nt_hash = bytes.fromhex(password_nt_hash)
        except ValueError:
            return keys
        keys += [derive_password_hash(nt_hash, sid), derive_password_hash(_domain_hash(nt_hash, sid), sid)]
    return keys


def user_master_keys(
    dpapi_dir: Path,
    user_folder: str,
    *,
    password: str | None = None,
    password_sha1: str | None = None,
    password_nt_hash: str | None = None,
) -> dict[str, MasterKeyFile]:
    """Every master key this derives for one user, by GUID (lowercase); empty when their Protect directory is absent or no secret opens any key.

    ``user_folder`` is where the browser decryption inputs say this user's files live in ``dpapi_dir`` (``Users/<username>``
    by convention, or the folder ``metadata.user_map`` names). The user's SID is the name of the one subdirectory the
    Protect tree there holds.
    """
    protect = dpapi_dir / user_folder / "AppData" / "Roaming" / "Microsoft" / "Protect"
    if not protect.is_dir() or not is_inside(protect, dpapi_dir):
        return {}
    sids = [entry.name for entry in protect.iterdir() if entry.is_dir() and entry.name.upper().startswith("S-1-5-") and is_inside(entry, dpapi_dir)]
    if len(sids) != 1:
        return {}
    sid = sids[0]
    candidates = _candidate_keys(sid, password=password, password_sha1=password_sha1, password_nt_hash=password_nt_hash)
    keys: dict[str, MasterKeyFile] = {}
    for guid, path in _master_key_files(protect / sid, dpapi_dir):
        master_key = _load_master_key(path)
        if master_key is not None and any(master_key.decrypt_with_key(candidate) for candidate in candidates):
            keys[guid] = master_key
    return keys


def _blob_length(data: bytes) -> int:
    """The number of bytes the blob occupies at the start of ``data``: where its last field, the signature, ends.

    The parser reads the blob field by field from a stream, so the position it stops at is the blob's own end. Whatever follows is
    padding, not part of the blob. Microsoft Edge pads its ``app_bound_encrypted_key`` with zero bytes, and the signature check fails if
    they are left in. The end is not found by stripping zero bytes (a signature may itself end in one) nor by searching for the
    signature's bytes (the same bytes may be repeated after the blob).
    """
    stream = io.BytesIO(data)
    c_blob.DPAPIBlob(stream)
    return stream.tell()


def decrypt_blob(data: bytes, master_keys: MasterKeys, *, entropy: bytes | None = None) -> bytes | None:
    """The clear text of a DPAPI blob using the master key its GUID names; ``None`` when the GUID is not held or it does not authenticate.

    Bytes after the blob's signature (padding) are ignored.
    """
    try:
        length = _blob_length(data)
        blob = Blob(data if length == len(data) else data[:length])
    except Exception:  # noqa: BLE001 -- not a DPAPI blob at all
        return None
    master_key = master_keys.get(blob.guid.lower())
    if master_key is None or not master_key.decrypted:
        return None
    try:
        decrypted = blob.decrypt(master_key.key, entropy=entropy)
    except Exception:  # noqa: BLE001 -- a structurally valid but malformed blob (e.g. an empty or misaligned cipher text) is "no value"
        return None
    if not decrypted:
        return None
    return blob.clear_text


def decrypt_v10_value(value: bytes, key: bytes) -> bytes | None:
    """Chromium's ``v10`` value: the prefix, a 12-byte nonce, the ciphertext, and a 16-byte AES-256-GCM tag.

    ``key`` must be exactly 32 bytes (ADR-0120): AES-GCM itself would also accept a 16- or 24-byte key and
    authenticate against it, which is not this format and is rejected rather than silently decrypted.
    """
    if len(key) != _V10_KEY_SIZE:
        return None
    if not value.startswith(_V10_PREFIX):
        return None
    body = value[len(_V10_PREFIX) :]
    if len(body) < _GCM_NONCE_SIZE + _GCM_TAG_SIZE:
        return None
    nonce, ciphertext, tag = body[:_GCM_NONCE_SIZE], body[_GCM_NONCE_SIZE:-_GCM_TAG_SIZE], body[-_GCM_TAG_SIZE:]
    try:
        cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
        return cipher.decrypt_and_verify(ciphertext, tag)
    except ValueError:
        # A key of the wrong length that somehow got past the check above (there is none today) would raise
        # here exactly like a failed tag check does; both mean this value does not open with this key.
        return None


def _os_crypt_value(document: object, name: str) -> object:
    """``Local State``'s ``os_crypt.<name>``; ``None`` when the document or its ``os_crypt`` is not an object."""
    os_crypt = document.get("os_crypt") if isinstance(document, dict) else None
    return os_crypt.get(name) if isinstance(os_crypt, dict) else None


def chromium_v10_key(local_state_path: Path, master_keys: MasterKeys) -> bytes | None:
    """The browser's AES key from ``Local State``: ``os_crypt.encrypted_key``, the required ``DPAPI`` prefix removed, decrypted as a blob.

    ``None`` when the decrypted blob is not exactly 32 bytes (ADR-0120): a DPAPI-authenticated but malformed or
    hostile ``Local State`` must not hand a wrong-sized key on to ``decrypt_v10_value``.
    """
    try:
        document = json.loads(local_state_path.read_bytes())
    except (OSError, ValueError):
        return None
    encoded = _os_crypt_value(document, "encrypted_key")
    if not isinstance(encoded, str):
        return None
    try:
        raw = b64decode(encoded, validate=True)
    except ValueError:
        return None
    if not raw.startswith(_DPAPI_KEY_PREFIX):
        return None
    key = decrypt_blob(raw[len(_DPAPI_KEY_PREFIX) :], master_keys)
    return key if key is not None and len(key) == _V10_KEY_SIZE else None


# ----------------------------------------------------------------------
# Local Service CNG key files (ADR-0120 flag 3's KSP key)
# ----------------------------------------------------------------------

#: The DPAPI entropy a Local Service CNG key file's embedded private-key blob is protected with (ADR-0120).
KSP_KEY_ENTROPY = b"xT5rZW5qVVbrvpuA\x00"
#: The fixed header of a CNG key file up to its name (``KULL_M_KEY_CNG_BLOB``, mimikatz ``kull_m_key.h``):
#: version, an unused field, the name/public/private-properties/private-key lengths, and 16 unused bytes.
_CNG_HEADER = struct.Struct("<7I16s")
_CNG_HEADER_VERSION = 1
#: ``BCRYPT_KEY_DATA_BLOB_HEADER``: magic ``KDBM`` (0x4D42444B little-endian), version, and the key data's length.
_BCRYPT_KEY_DATA_HEADER = struct.Struct("<3I")
_BCRYPT_KEY_DATA_MAGIC = 0x4D42444B


def _cng_private_key_blob(data: bytes) -> bytes | None:
    """The embedded DPAPI blob (``pPrivateKey``) of one CNG key file; ``None`` when the header or its lengths do not fit the file.

    Everything before it (the name and the public/private property blocks) is skipped by length alone: their own
    layout is not needed to reach ``pPrivateKey`` (mimikatz ``kull_m_key.c``).
    """
    if len(data) < _CNG_HEADER.size:
        return None
    version, _unused, name_len, _type, public_len, private_props_len, private_key_len, _unk = _CNG_HEADER.unpack_from(data)
    if version != _CNG_HEADER_VERSION:
        return None
    start = _CNG_HEADER.size + name_len + public_len + private_props_len
    end = start + private_key_len
    if end > len(data) or start < _CNG_HEADER.size:
        return None
    return data[start:end]


def _bcrypt_key_data(decrypted: bytes) -> bytes | None:
    """The raw key bytes of a decrypted ``BCRYPT_KEY_DATA_BLOB``; ``None`` when its magic, version or length do not check out."""
    if len(decrypted) < _BCRYPT_KEY_DATA_HEADER.size:
        return None
    magic, version, key_length = _BCRYPT_KEY_DATA_HEADER.unpack_from(decrypted)
    if magic != _BCRYPT_KEY_DATA_MAGIC or version != 1:
        return None
    key = decrypted[_BCRYPT_KEY_DATA_HEADER.size : _BCRYPT_KEY_DATA_HEADER.size + key_length]
    return key if len(key) == key_length else None


#: The three CNG key stores below ``windows_dpapi_dir`` that can hold Chrome's KSP key, in the order they are scanned: where it sits
#: differs between Windows and Chrome versions (ADR-0149).
KSP_KEY_STORES = (
    ("Windows", "ServiceProfiles", "LocalService", "AppData", "Roaming", "Microsoft", "Crypto", "Keys"),
    ("ProgramData", "Microsoft", "Crypto", "Keys"),
    ("ProgramData", "Microsoft", "Crypto", "SystemKeys"),
)


def ksp_keys(dpapi_dir: Path, system_keys: MasterKeys) -> list[bytes]:
    """Every KSP key this derives from the CNG key files of the three key stores, store by store (:data:`KSP_KEY_STORES`) and in
    sorted file-name order within each.

    Each file's ``pPrivateKey`` is itself an ordinary DPAPI blob naming one of the SYSTEM-scope master keys by
    GUID (``system_master_keys``), decrypted the same way any other DPAPI blob is. A file that is not a CNG key
    file, whose embedded blob does not authenticate, or whose decrypted payload is not a ``BCRYPT_KEY_DATA_BLOB``
    contributes nothing; it is not an error, since which key (if any) flag 3 needs is decided later, by which one
    authenticates there. A key is never chosen by the name of its file or of the key it holds (ADR-0149).
    """
    keys: list[bytes] = []
    for store in KSP_KEY_STORES:
        directory = dpapi_dir.joinpath(*store)
        try:
            if not directory.is_dir() or not is_inside(directory, dpapi_dir):
                continue
            names = sorted(directory.iterdir())
        except OSError:
            # A store that cannot be listed (a permission, a vanished directory) gives no candidate; the others are still read.
            continue
        for path in names:
            try:
                if not path.is_file() or not is_inside(path, dpapi_dir):
                    continue
                data = path.read_bytes()
            except OSError:
                # A file that cannot be inspected or read (a store that lists but cannot be traversed) gives no candidate.
                continue
            blob_data = _cng_private_key_blob(data)
            if blob_data is None:
                continue
            decrypted = decrypt_blob(blob_data, system_keys, entropy=KSP_KEY_ENTROPY)
            if decrypted is None:
                continue
            key = _bcrypt_key_data(decrypted)
            if key is not None:
                keys.append(key)
    return keys


# ----------------------------------------------------------------------
# App-bound ``v20`` browser key (ADR-0120)
# ----------------------------------------------------------------------

_APPB_PREFIX = b"APPB"
_U32 = struct.Struct("<I")
_V20_FLAG_AES_GCM = 1
_V20_FLAG_CHACHA = 2
_V20_FLAG_KSP = 3
_V20_KEY_SIZE = 32


@dataclass(frozen=True)
class ElevationConstants:
    """The three 32-byte keys Chrome's ``elevation_service.exe`` applies to an app-bound key (ADR-0120).

    ``aes_key`` opens flag 1 (AES-256-GCM), ``chacha_key`` flag 2 (ChaCha20-Poly1305) and ``xor_key`` is XORed onto
    the AES-CBC unwrap of flag 3. They are not in open Chromium; ``CHROME_ELEVATION_CONSTANTS`` holds the real
    values and their provenance.
    """

    aes_key: bytes
    chacha_key: bytes
    xor_key: bytes


#: Chrome's ElevationService constants (ADR-0120). Open Chromium does not contain them: they come from reverse
#: engineering of the Chrome-branded ``elevation_service.exe``. Sources: Alfred Abston, "Chrome ABE (v20) Offline
#: Password Decryption" (2026-06-12) and its PoC https://github.com/aabston/chrome-decrypt-offline, which states
#: each constant's use; two other public analyses (BrowserForensics, an Evolution RAT write-up) give the same
#: values. The flag 1 and 2 keys are also in dissect.target's ``plugins/apps/browser/chromium.py``. An authentication
#: failure keeps a wrong value from ever yielding plaintext; BRW-054 confirms flag 3 against real evidence.
CHROME_ELEVATION_CONSTANTS = ElevationConstants(
    aes_key=bytes.fromhex("b31c6e241ac846728da9c1fac4936651cffb944d143ab816276bcc6da0284787"),
    chacha_key=bytes.fromhex("e98f37d7f4e1fa433d19304dc2258042090e2d1d7eea7670d41f738d08729660"),
    xor_key=bytes.fromhex("ccf8a1cec56605b8517552ba1a2d061c03a29e90274fb2fcf59ba4b75c392390"),
)


def _elevation_content(envelope: bytes) -> bytes | None:
    """The content of an ElevationService envelope: ``u32 len, validation, u32 len, content``; ``None`` when a length overruns it."""
    if len(envelope) < _U32.size:
        return None
    (validation_len,) = _U32.unpack_from(envelope)
    content_len_at = _U32.size + validation_len
    if content_len_at + _U32.size > len(envelope):
        return None
    (content_len,) = _U32.unpack_from(envelope, content_len_at)
    start = content_len_at + _U32.size
    if start + content_len > len(envelope):
        return None
    return envelope[start : start + content_len]


def _unwrap_aead_flag(flag: int, body: bytes, constants: ElevationConstants) -> bytes | None:
    """Flags 1 and 2: a nonce, a 32-byte ciphertext and a tag, under the flag's constant.

    Two public sources disagree on where the tag sits: dissect.target puts it last, the Abston PoC first. Both
    layouts are the same length, so each is tried and the one that authenticates is kept (ADR-0120). This is
    the only place a failed authentication leads to another reading, and only to that one other layout.
    """
    if len(body) != _GCM_NONCE_SIZE + _GCM_TAG_SIZE + _V20_KEY_SIZE:
        return None
    nonce, rest = body[:_GCM_NONCE_SIZE], body[_GCM_NONCE_SIZE:]
    for ciphertext, tag in ((rest[:-_GCM_TAG_SIZE], rest[-_GCM_TAG_SIZE:]), (rest[_GCM_TAG_SIZE:], rest[:_GCM_TAG_SIZE])):
        try:
            if flag == _V20_FLAG_AES_GCM:
                return AES.new(constants.aes_key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ciphertext, tag)
            return ChaCha20_Poly1305.new(key=constants.chacha_key, nonce=nonce).decrypt_and_verify(ciphertext, tag)
        except ValueError:
            continue
    return None


def _unwrap_ksp_flag(body: bytes, constants: ElevationConstants, ksp: list[bytes]) -> bytes | None:
    """Flag 3: the wrapped key opens under each KSP key (AES-CBC, zero IV), is XORed with the constant, and GCM identifies the right file."""
    if len(body) != _V20_KEY_SIZE + _GCM_NONCE_SIZE + _V20_KEY_SIZE + _GCM_TAG_SIZE:
        return None
    wrapped = body[:_V20_KEY_SIZE]
    nonce = body[_V20_KEY_SIZE : _V20_KEY_SIZE + _GCM_NONCE_SIZE]
    ciphertext = body[_V20_KEY_SIZE + _GCM_NONCE_SIZE : -_GCM_TAG_SIZE]
    tag = body[-_GCM_TAG_SIZE:]
    for ksp_key in ksp:
        if len(ksp_key) != _V20_KEY_SIZE:
            continue
        unwrapped = AES.new(ksp_key, AES.MODE_CBC, iv=bytes(16)).decrypt(wrapped)
        gcm_key = bytes(a ^ b for a, b in zip(unwrapped, constants.xor_key, strict=True))
        try:
            return AES.new(gcm_key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ciphertext, tag)
        except ValueError:
            continue
    return None


def _unwrap_flag_content(content: bytes, constants: ElevationConstants, ksp: list[bytes]) -> bytes | None:
    """The browser key from the content; ``None`` when no AEAD authentication succeeds (never a fallback reading).

    Content of exactly 32 bytes is Microsoft Edge's key itself, with no flag (ADR-0121). Every flagged content is longer (61 or 93
    bytes), so the length alone tells the two apart.
    """
    if len(content) == _V20_KEY_SIZE:
        return content
    flag, body = content[:1], content[1:]
    if flag in (bytes([_V20_FLAG_AES_GCM]), bytes([_V20_FLAG_CHACHA])):
        return _unwrap_aead_flag(flag[0], body, constants)
    if flag == bytes([_V20_FLAG_KSP]):
        return _unwrap_ksp_flag(body, constants, ksp)
    return None


def chromium_v20_content(local_state_path: Path, system_keys: MasterKeys, user_keys: MasterKeys) -> bytes | None:
    """The ElevationService content (the flag and what follows it) of ``Local State``'s ``os_crypt.app_bound_encrypted_key``; ``None`` when a layer does not open.

    ``APPB`` is removed, the outer blob opens with a SYSTEM master key, the inner one with the user's, and the envelope
    is read. Whether the flag is one this reads is for :func:`is_supported_v20_flag`.
    """
    try:
        document = json.loads(local_state_path.read_bytes())
    except (OSError, ValueError):
        return None
    encoded = _os_crypt_value(document, "app_bound_encrypted_key")
    if not isinstance(encoded, str):
        return None
    try:
        raw = b64decode(encoded, validate=True)
    except ValueError:
        return None
    if not raw.startswith(_APPB_PREFIX):
        return None
    inner = decrypt_blob(raw[len(_APPB_PREFIX) :], system_keys)
    envelope = decrypt_blob(inner, user_keys) if inner is not None else None
    return _elevation_content(envelope) if envelope is not None else None


def is_ksp_flag(content: bytes) -> bool:
    """Whether the content is flag 3, which needs a KSP key (Edge's 32-byte key has no flag, whatever its first byte)."""
    return len(content) != _V20_KEY_SIZE and content[:1] == bytes([_V20_FLAG_KSP])


def is_supported_v20_flag(content: bytes) -> bool:
    """Whether this reads the content: Edge's 32-byte key, or a flag of 1, 2 or 3; an empty content has none."""
    return len(content) == _V20_KEY_SIZE or content[:1] in {bytes([_V20_FLAG_AES_GCM]), bytes([_V20_FLAG_CHACHA]), bytes([_V20_FLAG_KSP])}


def chromium_v20_key(
    local_state_path: Path,
    system_keys: MasterKeys,
    user_keys: MasterKeys,
    constants: ElevationConstants,
    ksp: list[bytes],
) -> bytes | None:
    """The browser's AES key from ``Local State``'s ``os_crypt.app_bound_encrypted_key``; ``None`` when any layer does not open.

    The content flag of the ElevationService envelope selects the final unwrap. An authentication failure ends the
    search: no other plaintext interpretation is tried.
    """
    content = chromium_v20_content(local_state_path, system_keys, user_keys)
    key = _unwrap_flag_content(content, constants, ksp) if content is not None else None
    return key if key is not None and len(key) == _V20_KEY_SIZE else None
