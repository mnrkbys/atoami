# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""App-bound ``v20`` browser key derivation (ADR-0120): the two DPAPI layers, the envelope and the three content flags.

The constants here are synthetic: these tests fix the layouts, not the Chrome-branded values.
"""

from __future__ import annotations

import json
import struct
from base64 import b64encode
from pathlib import Path

import pytest
from Crypto.Cipher import AES, ChaCha20_Poly1305

from atoami.core import windows_dpapi
from atoami.core.windows_dpapi import ElevationConstants
from tests.synthetic_dpapi import cred_system_bytes, dpapi_blob, master_key_file

MACHINE_KEY, USER_KEY = b"M" * 20, b"U" * 20
CREDENTIALS = windows_dpapi.CredSystem(cred_system_bytes(MACHINE_KEY, USER_KEY))
PROTECT_DIR = Path("Windows/System32/Microsoft/Protect/S-1-5-18")
CONSTANTS = ElevationConstants(aes_key=b"\x01" * 32, chacha_key=b"\x02" * 32, xor_key=b"\x5a" * 32)
BROWSER_KEY = bytes(range(32))
NONCE = b"N" * 12


def _master_keys(root: Path, raw_key: bytes) -> tuple[dict[str, windows_dpapi.MasterKeyFile], str]:
    guid, data = master_key_file(raw_key, MACHINE_KEY)
    directory = root / PROTECT_DIR
    directory.mkdir(parents=True)
    (directory / guid).write_bytes(data)
    return windows_dpapi.system_master_keys(root, CREDENTIALS), guid


def _envelope(content: bytes, validation: bytes = b"validation") -> bytes:
    return struct.pack("<I", len(validation)) + validation + struct.pack("<I", len(content)) + content


def _local_state(tmp_path: Path, envelope: bytes, system: tuple[dict, str, bytes], user: tuple[dict, str, bytes]) -> Path:
    _, user_guid, user_master = user
    _, system_guid, system_master = system
    inner = dpapi_blob(envelope, user_master, guid=user_guid)
    outer = dpapi_blob(inner, system_master, guid=system_guid)
    path = tmp_path / "Local State"
    path.write_text(json.dumps({"os_crypt": {"app_bound_encrypted_key": b64encode(b"APPB" + outer).decode()}}))
    return path


@pytest.fixture
def layers(tmp_path: Path):
    system_master, user_master = b"\xaa" * 64, b"\xbb" * 64
    system_keys, system_guid = _master_keys(tmp_path / "system", system_master)
    user_keys, user_guid = _master_keys(tmp_path / "user", user_master)
    return (system_keys, system_guid, system_master), (user_keys, user_guid, user_master)


def _flag_1(key: bytes, *, tag_first: bool = False) -> bytes:
    ciphertext, tag = AES.new(CONSTANTS.aes_key, AES.MODE_GCM, nonce=NONCE).encrypt_and_digest(key)
    return b"\x01" + NONCE + (tag + ciphertext if tag_first else ciphertext + tag)


def _flag_2(key: bytes, *, tag_first: bool = False) -> bytes:
    ciphertext, tag = ChaCha20_Poly1305.new(key=CONSTANTS.chacha_key, nonce=NONCE).encrypt_and_digest(key)
    return b"\x02" + NONCE + (tag + ciphertext if tag_first else ciphertext + tag)


def _flag_3(key: bytes, ksp_key: bytes) -> bytes:
    gcm_key = b"\x77" * 32
    unwrapped = bytes(a ^ b for a, b in zip(gcm_key, CONSTANTS.xor_key, strict=True))
    wrapped = AES.new(ksp_key, AES.MODE_CBC, iv=bytes(16)).encrypt(unwrapped)
    ciphertext, tag = AES.new(gcm_key, AES.MODE_GCM, nonce=NONCE).encrypt_and_digest(key)
    return b"\x03" + wrapped + NONCE + ciphertext + tag


def _derive(tmp_path: Path, layers, content: bytes, ksp: list[bytes] | None = None) -> bytes | None:
    system, user = layers
    path = _local_state(tmp_path, _envelope(content), system, user)
    return windows_dpapi.chromium_v20_key(path, system[0], user[0], CONSTANTS, ksp or [])


@pytest.mark.parametrize("tag_first", [False, True])
def test_flag_1_opens_with_the_aes_constant_whichever_end_holds_the_tag(tmp_path: Path, layers, tag_first: bool) -> None:
    assert _derive(tmp_path, layers, _flag_1(BROWSER_KEY, tag_first=tag_first)) == BROWSER_KEY


@pytest.mark.parametrize("tag_first", [False, True])
def test_flag_2_opens_with_the_chacha_constant_whichever_end_holds_the_tag(tmp_path: Path, layers, tag_first: bool) -> None:
    assert _derive(tmp_path, layers, _flag_2(BROWSER_KEY, tag_first=tag_first)) == BROWSER_KEY


@pytest.mark.parametrize("tag_first", [False, True])
def test_a_flag_1_or_2_content_that_authenticates_in_neither_layout_gives_nothing(tmp_path: Path, layers, tag_first: bool) -> None:
    for content in (bytearray(_flag_1(BROWSER_KEY, tag_first=tag_first)), bytearray(_flag_2(BROWSER_KEY, tag_first=tag_first))):
        content[20] ^= 1  # a ciphertext/tag byte in both layouts
        assert _derive(tmp_path, layers, bytes(content)) is None


def test_flag_3_is_identified_by_gcm_among_several_ksp_keys(tmp_path: Path, layers) -> None:
    content = _flag_3(BROWSER_KEY, b"K" * 32)
    assert _derive(tmp_path, layers, content, [b"X" * 32, b"K" * 32]) == BROWSER_KEY


def test_flag_3_without_a_matching_ksp_key_gives_nothing(tmp_path: Path, layers) -> None:
    content = _flag_3(BROWSER_KEY, b"K" * 32)
    assert _derive(tmp_path, layers, content, [b"X" * 32]) is None
    assert _derive(tmp_path, layers, content, []) is None


def test_flag_1_with_a_different_constant_fails_closed(tmp_path: Path, layers) -> None:
    system, user = layers
    path = _local_state(tmp_path, _envelope(_flag_1(BROWSER_KEY)), system, user)
    other = ElevationConstants(aes_key=b"\x09" * 32, chacha_key=CONSTANTS.chacha_key, xor_key=CONSTANTS.xor_key)
    assert windows_dpapi.chromium_v20_key(path, system[0], user[0], other, []) is None


@pytest.mark.parametrize("content", [b"", b"\x04" + b"\x00" * 60, b"\x01" + b"\x00" * 10, b"\x03" + b"\x00" * 10])
def test_an_unknown_flag_or_wrong_sized_content_gives_nothing(tmp_path: Path, layers, content: bytes) -> None:
    assert _derive(tmp_path, layers, content) is None


def test_a_tampered_tag_gives_nothing(tmp_path: Path, layers) -> None:
    content = bytearray(_flag_1(BROWSER_KEY))
    content[-1] ^= 1
    assert _derive(tmp_path, layers, bytes(content)) is None


@pytest.mark.parametrize("envelope", [b"", b"\xff\xff\xff\xff", struct.pack("<I", 2) + b"vv" + struct.pack("<I", 99) + b"x"])
def test_an_envelope_whose_lengths_overrun_gives_nothing(tmp_path: Path, layers, envelope: bytes) -> None:
    system, user = layers
    path = _local_state(tmp_path, envelope, system, user)
    assert windows_dpapi.chromium_v20_key(path, system[0], user[0], CONSTANTS, []) is None


def test_a_missing_appb_prefix_or_wrong_layer_keys_give_nothing(tmp_path: Path, layers) -> None:
    system, user = layers
    path = _local_state(tmp_path, _envelope(_flag_1(BROWSER_KEY)), system, user)
    assert windows_dpapi.chromium_v20_key(path, user[0], system[0], CONSTANTS, []) is None
    document = json.loads(path.read_text())
    document["os_crypt"]["app_bound_encrypted_key"] = b64encode(b"XXXX" + b"\x00" * 20).decode()
    path.write_text(json.dumps(document))
    assert windows_dpapi.chromium_v20_key(path, system[0], user[0], CONSTANTS, []) is None


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        "{}",
        '{"os_crypt": null}',
        '{"os_crypt": []}',
        '{"os_crypt": 42}',
        '{"os_crypt": {"app_bound_encrypted_key": 5}}',
        '{"os_crypt": {"app_bound_encrypted_key": "!!"}}',
    ],
)
def test_a_malformed_local_state_gives_nothing(tmp_path: Path, layers, text: str) -> None:
    system, user = layers
    path = tmp_path / "Local State"
    path.write_text(text)
    assert windows_dpapi.chromium_v20_key(path, system[0], user[0], CONSTANTS, []) is None
    assert windows_dpapi.chromium_v20_key(tmp_path / "missing", system[0], user[0], CONSTANTS, []) is None


def test_the_chrome_constants_are_three_distinct_32_byte_keys() -> None:
    constants = windows_dpapi.CHROME_ELEVATION_CONSTANTS
    keys = {constants.aes_key, constants.chacha_key, constants.xor_key}
    assert len(keys) == 3
    assert all(len(key) == 32 for key in keys)


def test_content_of_exactly_32_bytes_is_edges_key_itself(tmp_path: Path, layers) -> None:
    edge_key = bytes(range(50, 82))

    assert _derive(tmp_path, layers, edge_key) == edge_key


@pytest.mark.parametrize("length", [31, 33, 60, 94])
def test_content_of_any_other_length_without_a_valid_flag_gives_nothing(tmp_path: Path, layers, length: int) -> None:
    assert _derive(tmp_path, layers, bytes([9]) + bytes(length - 1)) is None


def test_a_flagged_content_is_never_taken_for_edges_key(tmp_path: Path, layers) -> None:
    """A flag 1, 2 or 3 content is at least 61 bytes, so a first byte of 1, 2 or 3 is a flag whenever the length is not 32."""
    assert _derive(tmp_path, layers, _flag_1(BROWSER_KEY)) == BROWSER_KEY
    assert _derive(tmp_path, layers, _flag_2(BROWSER_KEY)) == BROWSER_KEY
    assert _derive(tmp_path, layers, bytes([1]) + bytes(31)) == bytes([1]) + bytes(31)  # exactly 32 bytes: the key, whatever its first byte is


def test_the_supported_content_check_knows_edges_key_and_the_three_flags() -> None:
    assert windows_dpapi.is_supported_v20_flag(bytes(32))
    assert windows_dpapi.is_supported_v20_flag(b"\x01" + bytes(60))
    assert windows_dpapi.is_supported_v20_flag(b"\x02" + bytes(60))
    assert windows_dpapi.is_supported_v20_flag(b"\x03" + bytes(92))
    assert not windows_dpapi.is_supported_v20_flag(b"\x04" + bytes(60))
    assert not windows_dpapi.is_supported_v20_flag(b"")
