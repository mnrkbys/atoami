# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Firefox ``key4.db`` and NSS value decryption (BRW-053, the Firefox part; docs/design/07「ブラウザ復号素材の構築」, ADR-0120).

Every ``key4.db`` and NSS value here is synthetic, built by tests/synthetic_firefox_nss.py with ``asn1crypto`` (the
same library the reader uses) encoding the PBES2/PBKDF2 structures, so a round trip through this suite is the check
that atoami.core.firefox_nss reads what that encoding would itself produce. Every password is made up.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from atoami.core import firefox_nss
from tests.synthetic_firefox_nss import key4_db, nss_cbc_value

MASTER_KEY = b"K" * 32
PASSWORD = "correcthorsebattery"  # noqa: S105 -- a made-up Firefox test password


def test_the_master_key_opens_with_its_primary_password_and_not_with_a_wrong_one(tmp_path: Path) -> None:
    path = tmp_path / "key4.db"
    key4_db(path, PASSWORD, MASTER_KEY)

    assert firefox_nss.firefox_master_key(path, PASSWORD) == MASTER_KEY
    assert firefox_nss.firefox_master_key(path, "not-it") is None  # noqa: S106 -- a made-up wrong password


def test_an_empty_primary_password_is_a_real_password_not_an_omission(tmp_path: Path) -> None:
    path = tmp_path / "key4.db"
    key4_db(path, "", MASTER_KEY)

    assert firefox_nss.firefox_master_key(path, "") == MASTER_KEY
    assert firefox_nss.firefox_master_key(path, "a-primary-password") is None  # noqa: S106 -- made up


def test_a_missing_or_unreadable_key4_db_gives_no_key(tmp_path: Path) -> None:
    assert firefox_nss.firefox_master_key(tmp_path / "absent.db", PASSWORD) is None
    assert firefox_nss.firefox_master_key(tmp_path, PASSWORD) is None  # a directory, not a file


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda conn: conn.execute("DROP TABLE metadata"),
        lambda conn: conn.execute("DROP TABLE nssPrivate"),
        lambda conn: conn.execute("UPDATE nssPrivate SET a102 = x'00'"),
        lambda conn: conn.execute("DELETE FROM metadata WHERE id = 'password'"),
    ],
    ids=["no-metadata-table", "no-private-table", "wrong-cka-id", "no-password-row"],
)
def test_a_key4_db_missing_what_decryption_needs_gives_no_key(tmp_path: Path, corrupt) -> None:  # noqa: ANN001 -- a parametrized callable
    import sqlite3  # noqa: PLC0415

    path = tmp_path / "key4.db"
    key4_db(path, PASSWORD, MASTER_KEY)
    connection = sqlite3.connect(path)
    with connection:
        corrupt(connection)
    connection.close()

    assert firefox_nss.firefox_master_key(path, PASSWORD) is None


def test_decrypt_firefox_value_authenticates_a_login_field() -> None:
    username = nss_cbc_value(b"alice@example.com", MASTER_KEY)
    password = nss_cbc_value(b"a saved password", MASTER_KEY)

    assert firefox_nss.decrypt_firefox_value(username, MASTER_KEY) == b"alice@example.com"
    assert firefox_nss.decrypt_firefox_value(password, MASTER_KEY) == b"a saved password"


def test_decrypt_firefox_value_fails_closed_on_the_wrong_key_or_malformed_input() -> None:
    encrypted = nss_cbc_value(b"alice@example.com", MASTER_KEY)
    other_key = b"X" * 32

    assert firefox_nss.decrypt_firefox_value(encrypted, other_key) is None
    assert firefox_nss.decrypt_firefox_value("", MASTER_KEY) is None
    assert firefox_nss.decrypt_firefox_value("not valid base64 asn1!!", MASTER_KEY) is None


@pytest.mark.parametrize(
    "b64_der",
    ["MAA=", "BAF4"],
    ids=["empty-sequence", "bare-octet-string"],
)
def test_decrypt_firefox_value_fails_closed_on_structurally_valid_but_wrong_shaped_der(b64_der: str) -> None:
    """``decrypt_value`` indexes the decoded structure directly: a DER value of the wrong shape raises KeyError/TypeError, not ValueError."""
    assert firefox_nss.decrypt_firefox_value(b64_der, MASTER_KEY) is None


def test_the_whole_chain_from_key4_db_to_a_decrypted_login(tmp_path: Path) -> None:
    """The full path design 07 describes: key4.db -> the profile's master key -> a logins.json field."""
    path = tmp_path / "key4.db"
    key4_db(path, PASSWORD, MASTER_KEY)

    key = firefox_nss.firefox_master_key(path, PASSWORD)
    assert key is not None

    encrypted_username = nss_cbc_value(b"bob@example.com", key)
    assert firefox_nss.decrypt_firefox_value(encrypted_username, key) == b"bob@example.com"


def test_a_value_in_the_unauthenticated_gcm_layout_is_not_a_supported_format_and_is_never_opened() -> None:
    from base64 import b64encode  # noqa: PLC0415

    from Crypto.Cipher import AES  # noqa: PLC0415
    from Crypto.Util.Padding import pad  # noqa: PLC0415
    from dissect.target.plugins.apps.browser.firefox import CKA_ID  # noqa: PLC0415

    nonce = b"G" * 12
    untagged = b64encode(b"v10" + CKA_ID + nonce + AES.new(MASTER_KEY, AES.MODE_GCM, nonce=nonce).encrypt(pad(b"anything", 16))).decode()

    assert not firefox_nss.is_supported_value_format(untagged)
    assert firefox_nss.decrypt_firefox_value(untagged, MASTER_KEY) is None
    assert firefox_nss.is_supported_value_format(nss_cbc_value(b"alice", MASTER_KEY))
    # What it cannot parse at all is not a format it refuses: decrypt_firefox_value fails closed on it.
    assert firefox_nss.is_supported_value_format("not base64!!")
    assert firefox_nss.decrypt_firefox_value("not base64!!", MASTER_KEY) is None
