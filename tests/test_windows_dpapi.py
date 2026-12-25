# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Offline DPAPI key derivation and Chromium ``v10`` decryption (BRW-053, the v10 part; docs/design/07「ブラウザ復号素材の構築」, ADR-0120).

Every hive, master key, blob and password here is synthetic -- built by tests/synthetic_hive.py and
tests/synthetic_dpapi.py from the same key-derivation functions the readers use, so a round trip through this
suite is the check that atoami.core.windows_dpapi reads what those readers would themselves produce.
"""

from __future__ import annotations

import hashlib
import json
from base64 import b64encode
from pathlib import Path

import pytest
from Crypto.Cipher import AES

from atoami.core import windows_dpapi
from tests.synthetic_dpapi import (
    WINDOWS_PBKDF2_ITERATIONS,
    cred_system_bytes,
    domain_key,
    dpapi_blob,
    hash_key,
    lsa_secret_bytes,
    master_key_file,
    nt_hash,
    password_key,
    pol_ek_list_bytes,
    syskey_class_names,
)
from tests.synthetic_hive import REG_BINARY, REG_DWORD, Key, build_hive

BOOT_KEY = bytes(range(16))
LSA_KEY = bytes(range(32, 64))
MACHINE_KEY, USER_KEY = b"M" * 20, b"U" * 20
SID = "S-1-5-21-1-2-3-1001"
USER_MASTER_KEY = bytes(range(64))
PASSWORD = "correcthorsebattery"  # noqa: S105 -- a made-up DPAPI test password


def _system_root(*, boot_key: bytes = BOOT_KEY, current: int = 1, class_names: dict[str, str] | None = None) -> Key:
    root = Key("ROOT")
    lsa = root.add("ControlSet001").add("Control").add("Lsa")
    for name, class_name in (class_names or syskey_class_names(boot_key)).items():
        lsa.add(name).class_name = class_name.encode("utf-16-le")
    root.add("Select").values["Current"] = (REG_DWORD, current.to_bytes(4, "little"))
    return root


def _security_root(*, boot_key: bytes = BOOT_KEY, lsa_key: bytes = LSA_KEY, machine_key: bytes = MACHINE_KEY, user_key: bytes = USER_KEY) -> Key:
    root = Key("ROOT")
    policy = root.add("Policy")
    policy.add("PolEKList").values[""] = (REG_BINARY, pol_ek_list_bytes(boot_key, lsa_key))
    secret = policy.add("Secrets").add("DPAPI_SYSTEM").add("CurrVal")
    secret.values[""] = (REG_BINARY, lsa_secret_bytes(lsa_key, cred_system_bytes(machine_key, user_key)))
    return root


def _write_dpapi_dir(tmp_path: Path, system_root: Key, security_root: Key) -> Path:
    config = tmp_path / "Windows" / "System32" / "config"
    config.mkdir(parents=True)
    (config / "SYSTEM").write_bytes(build_hive(system_root))
    (config / "SECURITY").write_bytes(build_hive(security_root))
    return tmp_path


def test_system_credentials_are_derived_from_system_and_security(tmp_path: Path) -> None:
    dpapi_dir = _write_dpapi_dir(tmp_path, _system_root(), _security_root())

    credentials = windows_dpapi.system_credentials(dpapi_dir)

    assert credentials is not None
    assert (credentials.machine_key, credentials.user_key) == (MACHINE_KEY, USER_KEY)


@pytest.mark.parametrize(
    "break_it",
    [
        lambda system, _security: system.find("Select").values.__setitem__("Current", (REG_DWORD, (2).to_bytes(4, "little"))),
        lambda system, _security: system.find("ControlSet001\\Control\\Lsa").subkeys.pop(),
        lambda _system, security: security.find("Policy").find("PolEKList").values.pop(""),
        lambda _system, security: security.find("Policy\\Secrets\\DPAPI_SYSTEM\\CurrVal").values.__setitem__("", (REG_BINARY, b"\x00" * 60)),
    ],
    ids=["wrong-control-set", "missing-lsa-subkey", "no-polEKList", "unauthenticated-secret"],
)
def test_a_broken_hive_or_mismatched_step_gives_no_credentials(tmp_path: Path, break_it) -> None:  # noqa: ANN001 -- a parametrized callable
    system, security = _system_root(), _security_root()
    break_it(system, security)
    dpapi_dir = _write_dpapi_dir(tmp_path, system, security)

    assert windows_dpapi.system_credentials(dpapi_dir) is None


def test_missing_system_or_security_gives_no_credentials(tmp_path: Path) -> None:
    (tmp_path / "Windows" / "System32" / "config").mkdir(parents=True)

    assert windows_dpapi.system_credentials(tmp_path) is None


def test_a_non_numeric_current_control_set_gives_no_credentials_instead_of_raising(tmp_path: Path) -> None:
    system = _system_root()
    system.find("Select").values["Current"] = (REG_BINARY, b"not-a-number")
    dpapi_dir = _write_dpapi_dir(tmp_path, system, _security_root())

    assert windows_dpapi.system_credentials(dpapi_dir) is None


def _protect_dir(dpapi_dir: Path, user_folder: str, sid: str = SID) -> Path:
    protect = dpapi_dir / user_folder / "AppData" / "Roaming" / "Microsoft" / "Protect" / sid
    protect.mkdir(parents=True)
    return protect


def test_a_user_master_key_opens_with_its_password_and_not_with_a_wrong_one(tmp_path: Path) -> None:
    guid, data = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD))
    (_protect_dir(tmp_path, "Users/alice") / guid).write_bytes(data)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/alice", password=PASSWORD)
    wrong = windows_dpapi.user_master_keys(tmp_path, "Users/alice", password="not-it")  # noqa: S106 -- a made-up wrong password

    assert (opened.keys(), opened[guid].key) == ({guid}, USER_MASTER_KEY)
    assert wrong == {}


def test_a_master_key_is_derived_with_the_rounds_its_file_names(tmp_path: Path) -> None:
    """The other tests write one round to stay quick; this one writes the number Windows uses."""
    guid, data = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD), iterations=WINDOWS_PBKDF2_ITERATIONS)
    (_protect_dir(tmp_path, "Users/alice") / guid).write_bytes(data)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/alice", password=PASSWORD)

    assert opened[guid].key == USER_MASTER_KEY


def test_a_user_master_key_opens_with_its_password_sha1(tmp_path: Path) -> None:
    sha1 = b"\x07" * 20
    guid, data = master_key_file(USER_MASTER_KEY, hash_key(SID, sha1))
    (_protect_dir(tmp_path, "Users/bob") / guid).write_bytes(data)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/bob", password_sha1=sha1.hex())

    assert opened[guid].key == USER_MASTER_KEY


def _sealed_by(kind: str) -> bytes:
    """The key a master key is sealed with for each kind of account (ADR-0127), made from PASSWORD alone."""
    sha1 = hashlib.sha1(PASSWORD.encode("utf-16-le")).digest()  # noqa: S324 -- the DPAPI derivation of a local account
    return {
        "local": hash_key(SID, sha1),
        "domain": hash_key(SID, nt_hash(PASSWORD)),
        "domain10": domain_key(SID, nt_hash(PASSWORD)),
        # A key made from the SHA-1 as if it were an NT hash: no secret opens it except by guessing that, which nothing does.
        "sha1_through_pbkdf2": domain_key(SID, sha1),
    }[kind]


def _secrets(name: str) -> dict[str, str]:
    sha1 = hashlib.sha1(PASSWORD.encode("utf-16-le")).hexdigest()  # noqa: S324 -- the DPAPI derivation of a local account
    return {"password": PASSWORD, "password_sha1": sha1, "password_nt_hash": nt_hash(PASSWORD).hex()}[name]


@pytest.mark.parametrize(
    ("kind", "secret", "opens"),
    [
        ("local", "password", True),
        ("local", "password_sha1", True),
        ("local", "password_nt_hash", False),
        ("domain", "password", True),
        ("domain", "password_sha1", False),
        ("domain", "password_nt_hash", True),
        ("domain10", "password", True),
        ("domain10", "password_sha1", False),
        ("domain10", "password_nt_hash", True),
        ("sha1_through_pbkdf2", "password", False),
        ("sha1_through_pbkdf2", "password_sha1", False),
        ("sha1_through_pbkdf2", "password_nt_hash", False),
    ],
)
def test_each_kind_of_account_opens_with_the_secrets_that_make_its_key(tmp_path: Path, kind: str, secret: str, opens: bool) -> None:  # noqa: FBT001
    guid, data = master_key_file(USER_MASTER_KEY, _sealed_by(kind))
    (_protect_dir(tmp_path, "Users/dana") / guid).write_bytes(data)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/dana", **{secret: _secrets(secret)})

    assert (guid in opened) is opens
    if opens:
        assert opened[guid].key == USER_MASTER_KEY


def test_the_keys_are_tried_in_turn_until_one_master_key_in_a_directory_opens_each(tmp_path: Path) -> None:
    protect = _protect_dir(tmp_path, "Users/erin")
    guids = {}
    for kind in ("local", "domain", "domain10"):
        guid, data = master_key_file(USER_MASTER_KEY, _sealed_by(kind))
        (protect / guid).write_bytes(data)
        guids[kind] = guid

    by_password = windows_dpapi.user_master_keys(tmp_path, "Users/erin", password=PASSWORD)
    by_nt_hash = windows_dpapi.user_master_keys(tmp_path, "Users/erin", password_nt_hash=_secrets("password_nt_hash"))
    by_sha1 = windows_dpapi.user_master_keys(tmp_path, "Users/erin", password_sha1=_secrets("password_sha1"))

    assert set(by_password) == set(guids.values())
    assert set(by_nt_hash) == {guids["domain"], guids["domain10"]}
    assert set(by_sha1) == {guids["local"]}


@pytest.mark.parametrize("malformed", ["not hexadecimal!!", "abc", ""])
def test_an_nt_hash_that_is_not_hex_is_ignored_instead_of_raising(tmp_path: Path, malformed: str) -> None:
    guid, data = master_key_file(USER_MASTER_KEY, _sealed_by("domain"))
    (_protect_dir(tmp_path, "Users/bob") / guid).write_bytes(data)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/bob", password_nt_hash=malformed)

    assert opened == {}


def test_a_password_sha1_that_is_not_hex_is_ignored_instead_of_raising(tmp_path: Path) -> None:
    guid, data = master_key_file(USER_MASTER_KEY, hash_key(SID, b"\x07" * 20))
    (_protect_dir(tmp_path, "Users/bob") / guid).write_bytes(data)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/bob", password_sha1="not hexadecimal!!")  # noqa: S106 -- a made-up malformed hash

    assert opened == {}


def test_several_master_keys_under_one_sid_are_all_tried_and_only_the_opening_ones_are_kept(tmp_path: Path) -> None:
    protect = _protect_dir(tmp_path, "Users/carol")
    opening_guid, opening = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD))
    other_guid, other = master_key_file(b"\xff" * 64, password_key(SID, "a-different-password"))
    (protect / opening_guid).write_bytes(opening)
    (protect / other_guid).write_bytes(other)

    opened = windows_dpapi.user_master_keys(tmp_path, "Users/carol", password=PASSWORD)

    assert opened.keys() == {opening_guid}


@pytest.mark.parametrize("sids", [(), (SID, "S-1-5-21-9-9-9-9999")], ids=["no-sid-folder", "two-sid-folders"])
def test_without_exactly_one_sid_folder_nothing_is_opened(tmp_path: Path, sids: tuple[str, ...]) -> None:
    user_root = tmp_path / "Users/dave" / "AppData" / "Roaming" / "Microsoft" / "Protect"
    for sid in sids:
        (user_root / sid).mkdir(parents=True)

    assert windows_dpapi.user_master_keys(tmp_path, "Users/dave", password=PASSWORD) == {}


def test_a_user_with_no_protect_directory_at_all_opens_nothing(tmp_path: Path) -> None:
    (tmp_path / "Users/erin").mkdir(parents=True)

    assert windows_dpapi.user_master_keys(tmp_path, "Users/erin", password=PASSWORD) == {}


def test_system_master_keys_open_with_either_the_machine_or_the_user_key(tmp_path: Path) -> None:
    protect = tmp_path / "Windows" / "System32" / "Microsoft" / "Protect" / "S-1-5-18"
    protect.mkdir(parents=True)
    machine_guid, machine_data = master_key_file(b"\xaa" * 64, MACHINE_KEY)
    user_guid, user_data = master_key_file(b"\xbb" * 64, USER_KEY)
    (protect / machine_guid).write_bytes(machine_data)
    # The design keeps a SYSTEM-scope "User/<session-GUID>/" level too (ch.15): the depth should not matter.
    session = protect / "User" / "11111111-2222-3333-4444-555555555555"
    session.mkdir(parents=True)
    (session / user_guid).write_bytes(user_data)

    credentials = windows_dpapi.CredSystem(cred_system_bytes(MACHINE_KEY, USER_KEY))
    keys = windows_dpapi.system_master_keys(tmp_path, credentials)

    assert keys.keys() == {machine_guid, user_guid}


def test_decrypt_blob_needs_the_named_master_key_and_authenticates(tmp_path: Path) -> None:
    guid, mkf_data = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD))
    (_protect_dir(tmp_path, "Users/alice") / guid).write_bytes(mkf_data)
    master_keys = windows_dpapi.user_master_keys(tmp_path, "Users/alice", password=PASSWORD)
    blob = dpapi_blob(b"a secret value", USER_MASTER_KEY, guid=guid)
    other_guid_blob = dpapi_blob(b"a secret value", USER_MASTER_KEY, guid="11111111-1111-1111-1111-111111111111")

    assert windows_dpapi.decrypt_blob(blob, master_keys) == b"a secret value"
    assert windows_dpapi.decrypt_blob(other_guid_blob, master_keys) is None
    assert windows_dpapi.decrypt_blob(b"not a blob", master_keys) is None


def test_chromium_v10_key_requires_the_dpapi_prefix_and_decrypts_the_blob_underneath(tmp_path: Path) -> None:
    guid, mkf_data = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD))
    (_protect_dir(tmp_path, "Users/alice") / guid).write_bytes(mkf_data)
    master_keys = windows_dpapi.user_master_keys(tmp_path, "Users/alice", password=PASSWORD)
    chromium_key = b"K" * 32
    encrypted_key = dpapi_blob(chromium_key, USER_MASTER_KEY, guid=guid)
    local_state = tmp_path / "Local State"
    local_state.write_text(json.dumps({"os_crypt": {"encrypted_key": b64encode(b"DPAPI" + encrypted_key).decode()}}), encoding="utf-8")

    assert windows_dpapi.chromium_v10_key(local_state, master_keys) == chromium_key


@pytest.mark.parametrize(
    "local_state",
    [
        "not json",
        json.dumps({}),
        json.dumps({"os_crypt": {}}),
        json.dumps({"os_crypt": None}),
        json.dumps({"os_crypt": []}),
        json.dumps({"os_crypt": 42}),
        json.dumps({"os_crypt": {"encrypted_key": "not base64!!"}}),
        json.dumps({"os_crypt": {"encrypted_key": b64encode(b"NOPE" + b"x" * 40).decode()}}),
    ],
    ids=["not-json", "no-os-crypt", "no-encrypted-key", "null-os-crypt", "list-os-crypt", "number-os-crypt", "not-base64", "no-dpapi-prefix"],
)
def test_a_malformed_local_state_gives_no_key(tmp_path: Path, local_state: str) -> None:
    path = tmp_path / "Local State"
    path.write_text(local_state, encoding="utf-8")

    assert windows_dpapi.chromium_v10_key(path, {}) is None


def test_decrypt_v10_value_authenticates_and_a_tampered_value_fails_closed() -> None:
    key = b"K" * 32
    nonce, plaintext = b"N" * 12, b"a cookie's real value"
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(plaintext)
    value = b"v10" + nonce + ciphertext + tag

    assert windows_dpapi.decrypt_v10_value(value, key) == plaintext
    assert windows_dpapi.decrypt_v10_value(bytes([value[0], value[1], value[2] ^ 1]) + value[3:], key) is None
    assert windows_dpapi.decrypt_v10_value(value[:-1] + bytes([value[-1] ^ 1]), key) is None
    assert windows_dpapi.decrypt_v10_value(b"v11" + value[3:], key) is None
    assert windows_dpapi.decrypt_v10_value(b"v10tooshort", key) is None


@pytest.mark.parametrize("bad_key", [b"", b"K" * 15, b"K" * 17, b"K" * 33], ids=["empty", "15-bytes", "17-bytes", "33-bytes"])
def test_a_key_that_aes_gcm_itself_would_refuse_fails_closed_instead_of_raising(bad_key: bytes) -> None:
    """A derivation gone wrong on corrupt or hostile evidence must not abort the browser task."""
    value = b"v10" + b"N" * 12 + b"ciphertext-of-some-length" + b"T" * 16

    assert windows_dpapi.decrypt_v10_value(value, bad_key) is None


@pytest.mark.parametrize("key_size", [16, 24], ids=["aes-128", "aes-192"])
def test_a_16_or_24_byte_key_is_rejected_even_with_a_correctly_authenticating_tag(key_size: int) -> None:
    """ADR-0120 fixes the browser key at 32 bytes; AES-GCM itself accepts the other two sizes, so this must reject by its own rule."""
    key, nonce, plaintext = b"K" * key_size, b"N" * 12, b"a cookie's real value"
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(plaintext)

    assert windows_dpapi.decrypt_v10_value(b"v10" + nonce + ciphertext + tag, key) is None


def test_chromium_v10_key_rejects_a_dpapi_authenticated_blob_of_the_wrong_size(tmp_path: Path) -> None:
    guid, mkf_data = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD))
    (_protect_dir(tmp_path, "Users/alice") / guid).write_bytes(mkf_data)
    master_keys = windows_dpapi.user_master_keys(tmp_path, "Users/alice", password=PASSWORD)
    wrong_size_key = dpapi_blob(b"K" * 16, USER_MASTER_KEY, guid=guid)
    local_state = tmp_path / "Local State"
    local_state.write_text(json.dumps({"os_crypt": {"encrypted_key": b64encode(b"DPAPI" + wrong_size_key).decode()}}), encoding="utf-8")

    assert windows_dpapi.chromium_v10_key(local_state, master_keys) is None


def test_the_whole_chain_from_the_two_hives_to_a_decrypted_cookie_value(tmp_path: Path) -> None:
    """The full path design 07 describes: SYSTEM/SECURITY -> DPAPI_SYSTEM -> a user's own master key -> Local State -> AES-256-GCM."""
    dpapi_dir = _write_dpapi_dir(tmp_path, _system_root(), _security_root())
    guid, mkf_data = master_key_file(USER_MASTER_KEY, password_key(SID, PASSWORD))
    (_protect_dir(dpapi_dir, "Users/alice") / guid).write_bytes(mkf_data)

    # system_credentials is not needed on this path (the user's own master key, not SYSTEM's, protects their Protect
    # directory): it is exercised separately above, and here to show both derivations coexist on one dpapi_dir.
    assert windows_dpapi.system_credentials(dpapi_dir) is not None

    user_keys = windows_dpapi.user_master_keys(dpapi_dir, "Users/alice", password=PASSWORD)
    chromium_key = b"K" * 32
    encrypted_key = dpapi_blob(chromium_key, USER_MASTER_KEY, guid=guid)
    local_state = dpapi_dir / "Local State"
    local_state.write_text(json.dumps({"os_crypt": {"encrypted_key": b64encode(b"DPAPI" + encrypted_key).decode()}}), encoding="utf-8")
    browser_key = windows_dpapi.chromium_v10_key(local_state, user_keys)
    assert browser_key == chromium_key

    nonce, plaintext = b"N" * 12, b"session=abc123; secure cookie value"
    cipher = AES.new(browser_key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(plaintext)

    assert windows_dpapi.decrypt_v10_value(b"v10" + nonce + ciphertext + tag, browser_key) == plaintext


def test_a_hive_that_is_a_link_out_of_the_key_material_gives_no_credentials(tmp_path: Path) -> None:
    key_material = tmp_path / "dpapi"
    key_material.mkdir()
    outside = _write_dpapi_dir(tmp_path / "elsewhere", _system_root(), _security_root())
    config = key_material / "Windows" / "System32" / "config"
    config.mkdir(parents=True)
    (config / "SYSTEM").symlink_to(outside / "Windows" / "System32" / "config" / "SYSTEM")
    (config / "SECURITY").symlink_to(outside / "Windows" / "System32" / "config" / "SECURITY")

    assert windows_dpapi.system_credentials(key_material) is None
    assert windows_dpapi.system_credentials(outside) is not None


def test_system_credentials_are_derived_from_hives_whose_transaction_logs_must_be_applied(tmp_path: Path) -> None:
    from tests.synthetic_hive import build_transaction_log  # noqa: PLC0415

    system, security = _system_root(), _security_root()
    config = tmp_path / "Windows" / "System32" / "config"
    config.mkdir(parents=True)
    for name, root in (("SYSTEM", system), ("SECURITY", security)):
        (config / name).write_bytes(build_hive(root, dirty=True))
        (config / f"{name}.LOG1").write_bytes(build_transaction_log(build_hive(root)))

    credentials = windows_dpapi.system_credentials(tmp_path)

    assert credentials is not None
    assert (credentials.machine_key, credentials.user_key) == (MACHINE_KEY, USER_KEY)


def _blob_whose_signature_ends_in_a_zero_byte(master_key: bytes, guid: str) -> bytes:
    """A DPAPI blob over a plaintext found by search so that the last byte of its signature is 0x00 (about one in 256)."""
    from dissect.target.plugins.os.windows.dpapi.blob import Blob  # noqa: PLC0415

    for number in range(20_000):
        blob = dpapi_blob(f"plaintext-{number}".encode(), master_key, guid=guid)
        if Blob(blob).sign.endswith(b"\x00"):
            return blob
    msg = "no blob with a signature ending in a zero byte was found"
    raise AssertionError(msg)


def _keys_for(tmp_path: Path, master_key: bytes) -> tuple[dict[str, windows_dpapi.MasterKeyFile], str]:
    guid, data = master_key_file(master_key, MACHINE_KEY)
    directory = tmp_path / "Windows" / "System32" / "Microsoft" / "Protect" / "S-1-5-18"
    directory.mkdir(parents=True)
    (directory / guid).write_bytes(data)
    return windows_dpapi.system_master_keys(tmp_path, windows_dpapi.CredSystem(cred_system_bytes(MACHINE_KEY, USER_KEY))), guid


def test_a_blob_followed_by_padding_zero_bytes_is_read_as_the_blob_alone(tmp_path: Path) -> None:
    keys, guid = _keys_for(tmp_path, b"\x5a" * 64)
    blob = dpapi_blob(b"edge padding case", b"\x5a" * 64, guid=guid)

    assert windows_dpapi.decrypt_blob(blob, keys) == b"edge padding case"
    assert windows_dpapi.decrypt_blob(blob + bytes(582), keys) == b"edge padding case"


def test_padding_after_a_signature_that_ends_in_a_zero_byte_does_not_cut_the_signature(tmp_path: Path) -> None:
    keys, guid = _keys_for(tmp_path, b"\x5b" * 64)
    blob = _blob_whose_signature_ends_in_a_zero_byte(b"\x5b" * 64, guid)

    assert windows_dpapi.decrypt_blob(blob, keys) is not None
    assert windows_dpapi.decrypt_blob(blob + bytes(100), keys) is not None
    # Stripping every zero byte at the end, as a plain strip would, loses a byte of that signature and breaks a good blob.
    assert windows_dpapi.decrypt_blob(blob.rstrip(b"\x00"), keys) is None


def test_a_tampered_blob_with_padding_still_fails_to_authenticate(tmp_path: Path) -> None:
    keys, guid = _keys_for(tmp_path, b"\x5c" * 64)
    blob = bytearray(dpapi_blob(b"tamper", b"\x5c" * 64, guid=guid))
    blob[-70] ^= 1

    assert windows_dpapi.decrypt_blob(bytes(blob) + bytes(50), keys) is None


def test_bytes_after_the_blob_that_repeat_its_signature_do_not_move_its_end(tmp_path: Path) -> None:
    from dissect.target.plugins.os.windows.dpapi.blob import Blob  # noqa: PLC0415

    keys, guid = _keys_for(tmp_path, b"\x5d" * 64)
    blob = dpapi_blob(b"repeated signature tail", b"\x5d" * 64, guid=guid)
    signature = Blob(blob).sign

    assert windows_dpapi.decrypt_blob(blob + signature, keys) == b"repeated signature tail"
    assert windows_dpapi.decrypt_blob(blob + signature + bytes(582), keys) == b"repeated signature tail"
    assert windows_dpapi.decrypt_blob(blob + b"trailing text" + signature, keys) == b"repeated signature tail"


@pytest.mark.parametrize("hive", ["SYSTEM", "SECURITY"])
def test_ykn_005_a_key_name_yarp_rejects_gives_no_secret_rather_than_an_exception(tmp_path: Path, hive: str) -> None:
    """ADR-0241: the walk of SYSTEM's Lsa or SECURITY's Policy meets a key name holding ``\\``, which yarp rejects."""
    system_root, security_root = _system_root(), _security_root()
    if hive == "SYSTEM":
        system_root.add("ControlSet001").add("Control").add("Lsa").add("Bad\\Name")
    else:
        security_root.add("Policy").add("Bad\\Name")
    assert windows_dpapi.system_credentials(_write_dpapi_dir(tmp_path, system_root, security_root)) is None
