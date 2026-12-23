# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""CNG key-file parsing for app-bound encryption flag 3, over the three key stores (BRW-053, the KSP part; ADR-0120, ADR-0149).

Every CNG key file, DPAPI blob and key here is synthetic, built by tests/synthetic_dpapi.py. The CNG header
layout and the fixed entropy are cited in ADR-0120 to mimikatz's ``kull_m_key.h``/``.c`` (cross-checked against
SharpDPAPI); this suite is the check that atoami.core.windows_dpapi reads what that layout describes.

A CNG file's private-key region is itself an ordinary DPAPI blob naming an S-1-5-18 master key by GUID, so every
test here goes through the same two steps a real run would: a SYSTEM-scope master-key file, opened by
``system_master_keys``, and then the CNG file's blob decrypted against it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from atoami.core import windows_dpapi
from tests.synthetic_dpapi import bcrypt_key_data_blob, cng_key_file, cred_system_bytes, dpapi_blob, malformed_dpapi_blob, master_key_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest

MACHINE_KEY, USER_KEY = b"M" * 20, b"U" * 20
CREDENTIALS = windows_dpapi.CredSystem(cred_system_bytes(MACHINE_KEY, USER_KEY))
KEYS_DIR = Path("Windows/ServiceProfiles/LocalService/AppData/Roaming/Microsoft/Crypto/Keys")
PROTECT_DIR = Path("Windows/System32/Microsoft/Protect/S-1-5-18")


PROGRAM_DATA_KEYS_DIR = Path("ProgramData/Microsoft/Crypto/Keys")
SYSTEM_KEYS_DIR = Path("ProgramData/Microsoft/Crypto/SystemKeys")


def _write_key_file(tmp_path: Path, name: str, data: bytes, store: Path = KEYS_DIR) -> None:
    directory = tmp_path / store
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_bytes(data)


def _system_master_key(tmp_path: Path, raw_key: bytes, *, opened_by: bytes) -> str:
    """A real S-1-5-18 master-key file under ``tmp_path``, opened by ``opened_by`` (the machine or the user key); returns its GUID."""
    guid, data = master_key_file(raw_key, opened_by)
    directory = tmp_path / PROTECT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    (directory / guid).write_bytes(data)
    return guid


def _system_keys(tmp_path: Path) -> dict[str, windows_dpapi.MasterKeyFile]:
    return windows_dpapi.system_master_keys(tmp_path, CREDENTIALS)


def _cng_file(ksp_key: bytes, master_key: bytes, guid: str) -> bytes:
    blob = dpapi_blob(bcrypt_key_data_blob(ksp_key), master_key, guid=guid, entropy=windows_dpapi.KSP_KEY_ENTROPY)
    return cng_key_file(blob, public_properties=b"pub-props", private_properties=b"priv-props-are-their-own-blob")


def test_a_ksp_key_opens_with_the_machine_key_and_with_the_user_key(tmp_path: Path) -> None:
    machine_master, user_master = b"\xaa" * 64, b"\xbb" * 64
    machine_guid = _system_master_key(tmp_path, machine_master, opened_by=MACHINE_KEY)
    user_guid = _system_master_key(tmp_path, user_master, opened_by=USER_KEY)
    _write_key_file(tmp_path, "machine-protected", _cng_file(b"K" * 32, machine_master, machine_guid))
    _write_key_file(tmp_path, "user-protected", _cng_file(b"L" * 32, user_master, user_guid))

    keys = windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path))

    assert sorted(keys) == sorted([b"K" * 32, b"L" * 32])


def test_files_are_tried_in_sorted_name_order(tmp_path: Path) -> None:
    master = b"\xcc" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "zzz", _cng_file(b"Z" * 16, master, guid))
    _write_key_file(tmp_path, "aaa", _cng_file(b"A" * 16, master, guid))

    keys = windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path))

    assert keys == [b"A" * 16, b"Z" * 16]


def test_a_file_whose_blob_names_no_held_master_key_contributes_nothing(tmp_path: Path) -> None:
    master = b"\xdd" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "unknown-guid", _cng_file(b"N" * 32, master, "00000000-0000-0000-0000-000000000000"))
    other_master = b"\xee" * 64  # never opened, so decrypt_blob has nothing to try it with even if the GUID matched
    _write_key_file(tmp_path, "unopened-master", _cng_file(b"O" * 32, other_master, guid))

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == []


def test_a_file_with_the_wrong_entropy_contributes_nothing(tmp_path: Path) -> None:
    master = b"\xff" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    wrong_entropy_blob = dpapi_blob(bcrypt_key_data_blob(b"N" * 32), master, guid=guid, entropy=b"wrong")
    _write_key_file(tmp_path, "wrong-entropy", cng_key_file(wrong_entropy_blob))

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == []


def test_a_decrypted_payload_that_is_not_a_bcrypt_key_data_blob_contributes_nothing(tmp_path: Path) -> None:
    master = b"\x11" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    not_a_key_blob = dpapi_blob(b"not the right magic at all", master, guid=guid, entropy=windows_dpapi.KSP_KEY_ENTROPY)
    _write_key_file(tmp_path, "not-bcrypt", cng_key_file(not_a_key_blob))

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == []


def test_a_structurally_dpapi_like_but_malformed_blob_is_skipped_and_scanning_continues(tmp_path: Path) -> None:
    """``Blob.decrypt`` can itself raise on a malformed-but-parseable blob (e.g. an empty cipher text); that must not abort later files."""
    master = b"\x22" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    malformed = malformed_dpapi_blob(guid)
    _write_key_file(tmp_path, "aaa-malformed", cng_key_file(malformed))
    _write_key_file(tmp_path, "zzz-good", _cng_file(b"G" * 32, master, guid))

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"G" * 32]


def test_a_file_that_is_not_a_cng_key_file_at_all_is_skipped(tmp_path: Path) -> None:
    master = b"\x33" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "junk", b"not a cng key file")
    _write_key_file(tmp_path, "short", b"\x01\x00\x00\x00")
    _write_key_file(tmp_path, "good", _cng_file(b"G" * 32, master, guid))

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"G" * 32]


def test_a_header_whose_lengths_overrun_the_file_is_skipped(tmp_path: Path) -> None:
    master = b"\x44" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    good = _cng_file(b"G" * 32, master, guid)
    truncated = good[: len(good) - 10]
    _write_key_file(tmp_path, "truncated", truncated)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == []


def test_a_header_of_the_wrong_version_is_skipped(tmp_path: Path) -> None:
    master = b"\x55" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    good = _cng_file(b"G" * 32, master, guid)
    wrong_version = (2).to_bytes(4, "little") + good[4:]
    _write_key_file(tmp_path, "wrong-version", wrong_version)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == []


def test_a_missing_keys_directory_gives_no_keys(tmp_path: Path) -> None:
    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == []


def test_the_public_and_private_property_blocks_are_skipped_by_length_alone(tmp_path: Path) -> None:
    """The property blocks need no parsing of their own to reach pPrivateKey (mimikatz kull_m_key.c)."""
    master = b"\x66" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    blob = dpapi_blob(bcrypt_key_data_blob(b"P" * 32), master, guid=guid, entropy=windows_dpapi.KSP_KEY_ENTROPY)
    garbage_properties = b"\x00\xff" * 50
    _write_key_file(tmp_path, "with-properties", cng_key_file(blob, public_properties=garbage_properties, private_properties=garbage_properties * 2))

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"P" * 32]


def test_a_key_file_that_is_a_link_out_of_the_key_material_is_not_read(tmp_path: Path) -> None:
    key_material = tmp_path / "dpapi"
    master = b"\xee" * 64
    guid = _system_master_key(key_material, master, opened_by=MACHINE_KEY)
    _write_key_file(key_material, "inside", _cng_file(b"I" * 16, master, guid))
    outside = tmp_path / "outside-key-file"
    outside.write_bytes(_cng_file(b"O" * 16, master, guid))
    (key_material / KEYS_DIR / "linked").symlink_to(outside)

    keys = windows_dpapi.ksp_keys(key_material, _system_keys(key_material))

    assert keys == [b"I" * 16]


# ----------------------------------------------------------------------
# The three key stores (ADR-0149)
# ----------------------------------------------------------------------


def test_every_store_is_scanned_in_the_fixed_order_and_each_in_name_order(tmp_path: Path) -> None:
    master = b"\x77" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    # Written in the reverse of the scan order, and with names that sort the other way, so only the order of the stores decides.
    _write_key_file(tmp_path, "aaa", _cng_file(b"S" * 32, master, guid), SYSTEM_KEYS_DIR)
    _write_key_file(tmp_path, "zzz", _cng_file(b"T" * 32, master, guid), SYSTEM_KEYS_DIR)
    _write_key_file(tmp_path, "mmm", _cng_file(b"P" * 32, master, guid), PROGRAM_DATA_KEYS_DIR)
    _write_key_file(tmp_path, "zzz", _cng_file(b"L" * 32, master, guid), KEYS_DIR)
    _write_key_file(tmp_path, "aaa", _cng_file(b"K" * 32, master, guid), KEYS_DIR)

    keys = windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path))

    assert keys == [b"K" * 32, b"L" * 32, b"P" * 32, b"S" * 32, b"T" * 32]


def test_a_key_in_only_one_store_is_found_whichever_store_it_is(tmp_path: Path) -> None:
    master = b"\x88" * 64
    for number, store in enumerate((KEYS_DIR, PROGRAM_DATA_KEYS_DIR, SYSTEM_KEYS_DIR)):
        root = tmp_path / f"host{number}"
        guid = _system_master_key(root, master, opened_by=MACHINE_KEY)
        _write_key_file(root, "only", _cng_file(b"O" * 32, master, guid), store)

        assert windows_dpapi.ksp_keys(root, _system_keys(root)) == [b"O" * 32]


def test_a_store_that_is_missing_or_holds_no_candidate_does_not_hide_the_others(tmp_path: Path) -> None:
    master = b"\x99" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "junk", b"not a cng key file", KEYS_DIR)
    not_kdbm = dpapi_blob(b"an RSA2 blob, not a key data blob", master, guid=guid, entropy=windows_dpapi.KSP_KEY_ENTROPY)
    _write_key_file(tmp_path, "rsa", cng_key_file(not_kdbm), PROGRAM_DATA_KEYS_DIR)
    _write_key_file(tmp_path, "chrome", _cng_file(b"C" * 32, master, guid), SYSTEM_KEYS_DIR)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"C" * 32]


def test_a_key_file_that_is_a_link_out_of_a_program_data_store_is_not_read(tmp_path: Path) -> None:
    key_material = tmp_path / "dpapi"
    master = b"\xaa" * 64
    guid = _system_master_key(key_material, master, opened_by=MACHINE_KEY)
    outside = tmp_path / "outside-key-file"
    outside.write_bytes(_cng_file(b"O" * 16, master, guid))
    for store in (PROGRAM_DATA_KEYS_DIR, SYSTEM_KEYS_DIR):
        (key_material / store).mkdir(parents=True)
        (key_material / store / "linked").symlink_to(outside)

    assert windows_dpapi.ksp_keys(key_material, _system_keys(key_material)) == []


def test_a_whole_store_that_is_a_link_out_of_the_key_material_is_not_read(tmp_path: Path) -> None:
    key_material = tmp_path / "dpapi"
    master = b"\xbb" * 64
    guid = _system_master_key(key_material, master, opened_by=MACHINE_KEY)
    outside = tmp_path / "outside-store"
    outside.mkdir()
    (outside / "key").write_bytes(_cng_file(b"O" * 16, master, guid))
    (key_material / SYSTEM_KEYS_DIR.parent).mkdir(parents=True)
    (key_material / SYSTEM_KEYS_DIR).symlink_to(outside, target_is_directory=True)

    assert windows_dpapi.ksp_keys(key_material, _system_keys(key_material)) == []


def _unlistable(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Make the directories named ``names`` fail to list, as a directory without the permission to read it does."""
    real = Path.iterdir

    def iterdir(self: Path) -> Iterator[Path]:
        if self.name in names:
            msg = "denied"
            raise PermissionError(msg)
        return real(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)


def test_a_store_that_cannot_be_listed_does_not_stop_the_scan_of_the_later_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    master = b"\xcc" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "unreachable", _cng_file(b"L" * 32, master, guid), KEYS_DIR)
    _write_key_file(tmp_path, "chrome", _cng_file(b"C" * 32, master, guid), SYSTEM_KEYS_DIR)
    _unlistable(monkeypatch, KEYS_DIR.name)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"C" * 32]


def test_a_store_that_cannot_be_listed_does_not_lose_what_the_earlier_stores_gave(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    master = b"\xdd" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "service", _cng_file(b"L" * 32, master, guid), KEYS_DIR)
    _write_key_file(tmp_path, "unreachable", _cng_file(b"C" * 32, master, guid), SYSTEM_KEYS_DIR)
    _unlistable(monkeypatch, SYSTEM_KEYS_DIR.name)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"L" * 32]


def test_a_file_that_cannot_be_inspected_after_a_successful_listing_gives_no_candidate_and_the_scan_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    master = b"\xee" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "denied", _cng_file(b"L" * 32, master, guid), KEYS_DIR)
    _write_key_file(tmp_path, "chrome", _cng_file(b"C" * 32, master, guid), SYSTEM_KEYS_DIR)
    real = Path.is_file

    def is_file(self: Path) -> bool:
        # The store lists its names but denies the traversal needed to stat what is in it.
        if self.name == "denied":
            msg = "denied"
            raise PermissionError(msg)
        return real(self)

    monkeypatch.setattr(Path, "is_file", is_file)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"C" * 32]


def test_a_file_whose_location_cannot_be_resolved_gives_no_candidate_and_the_scan_goes_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    master = b"\xff" * 64
    guid = _system_master_key(tmp_path, master, opened_by=MACHINE_KEY)
    _write_key_file(tmp_path, "unresolvable", _cng_file(b"L" * 32, master, guid), KEYS_DIR)
    _write_key_file(tmp_path, "chrome", _cng_file(b"C" * 32, master, guid), SYSTEM_KEYS_DIR)
    real = windows_dpapi.is_inside

    def is_inside(path: Path, root: Path) -> bool:
        if path.name == "unresolvable":
            msg = "loop"
            raise OSError(msg)
        return real(path, root)

    monkeypatch.setattr(windows_dpapi, "is_inside", is_inside)

    assert windows_dpapi.ksp_keys(tmp_path, _system_keys(tmp_path)) == [b"C" * 32]
