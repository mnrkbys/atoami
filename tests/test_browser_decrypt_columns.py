# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The decrypted columns of the Chromium capabilities (BRW-053, the column part; docs/design/10-normalized-schema.md 10.11, ADR-0120).

The DPAPI layers are real synthetic ones (tests/synthetic_dpapi.py); only the SYSTEM/SECURITY hives are replaced, by the ``DPAPI_SYSTEM``
secret they would give, which tests/test_windows_dpapi.py covers on its own.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
from base64 import b64encode
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from asn1crypto import core
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from dissect.target.plugins.apps.browser.firefox import CKA_ID

from atoami.core import windows_dpapi
from atoami.core.browser_decryption import BrowserDecryption, ChromiumKeys, FirefoxSecret, UserSecret
from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import page_state_files as ps
from tests.fixtures.browser import snss_files as sn
from tests.fixtures.browser import synthetic as fx
from tests.synthetic_dpapi import (
    bcrypt_key_data_blob,
    cng_key_file,
    cred_system_bytes,
    domain_key,
    dpapi_blob,
    hash_key,
    master_key_file,
    nt_hash,
    password_key,
)
from tests.synthetic_firefox_nss import _der_sequence, key4_db, nss_3des_value, nss_cbc_value

SID = "S-1-5-21-1-2-3-1001"
PASSWORD = "correct horse battery staple"  # noqa: S105 -- a made-up DPAPI test password
USER_MASTER, SYSTEM_MASTER = b"\x11" * 64, b"\x22" * 64
MACHINE_KEY, USER_KEY = b"M" * 20, b"U" * 20
BROWSER_KEY, APP_KEY = bytes(range(32)), bytes(range(100, 132))
NONCE = b"N" * 12
HOST = ".example.test"
FAILED, KEY, UNSUPPORTED = "W_BROWSER_DECRYPTION_FAILED", "W_BROWSER_DECRYPTION_KEY_UNAVAILABLE", "W_BROWSER_DECRYPTION_UNSUPPORTED"


def _seal(prefix: bytes, key: bytes, plain: bytes) -> bytes:
    ciphertext, tag = AES.new(key, AES.MODE_GCM, nonce=NONCE).encrypt_and_digest(plain)
    return prefix + NONCE + ciphertext + tag


def _host_bound(text: str, host: str = HOST) -> bytes:
    return hashlib.sha256(host.encode()).digest() + text.encode()


def _envelope_flag_1(key: bytes) -> bytes:
    ciphertext, tag = AES.new(windows_dpapi.CHROME_ELEVATION_CONSTANTS.aes_key, AES.MODE_GCM, nonce=NONCE).encrypt_and_digest(key)
    content = b"\x01" + NONCE + ciphertext + tag
    return struct.pack("<I", 4) + b"vali" + struct.pack("<I", len(content)) + content


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A Chrome profile of ``alice`` whose Local State holds a v10 key and a v20 key, and the key material that opens them."""
    monkeypatch.setattr(windows_dpapi, "system_credentials", lambda _dir: windows_dpapi.CredSystem(cred_system_bytes(MACHINE_KEY, USER_KEY)))
    artifact = tmp_path / "artifact"
    base = fx.chromium_tree(artifact)
    dpapi = tmp_path / "dpapi"
    user_guid, user_file = master_key_file(USER_MASTER, password_key(SID, PASSWORD))
    system_guid, system_file = master_key_file(SYSTEM_MASTER, MACHINE_KEY)
    (dpapi / "Users" / "alice" / "AppData" / "Roaming" / "Microsoft" / "Protect" / SID).mkdir(parents=True)
    (dpapi / "Users" / "alice" / "AppData" / "Roaming" / "Microsoft" / "Protect" / SID / user_guid).write_bytes(user_file)
    (dpapi / "Windows" / "System32" / "Microsoft" / "Protect" / "S-1-5-18").mkdir(parents=True)
    (dpapi / "Windows" / "System32" / "Microsoft" / "Protect" / "S-1-5-18" / system_guid).write_bytes(system_file)
    v10 = b64encode(b"DPAPI" + dpapi_blob(BROWSER_KEY, USER_MASTER, guid=user_guid)).decode()
    inner = dpapi_blob(_envelope_flag_1(APP_KEY), USER_MASTER, guid=user_guid)
    v20 = b64encode(b"APPB" + dpapi_blob(inner, SYSTEM_MASTER, guid=system_guid)).decode()
    (base / "Local State").write_text(json.dumps({"os_crypt": {"encrypted_key": v10, "app_bound_encrypted_key": v20}}), encoding="utf-8")
    decryption = BrowserDecryption(
        dpapi_dir=dpapi,
        windows_users={"alice": UserSecret(PASSWORD)},
        user_folders={"alice": "alice"},
        dpapi_folders={"alice": ("Users/alice",)},
    )
    return {
        "tmp": tmp_path,
        "artifact": artifact,
        "base": base,
        "decryption": decryption,
        "dpapi": dpapi,
        "user_guid": user_guid,
        "system_guid": system_guid,
    }


def _run(world: dict[str, Any], capability: str, decryption: BrowserDecryption | None) -> tuple[RunContext, list[dict[str, Any]]]:
    tmp_path = world["tmp"]
    context = RunContext(
        host_id="host-1",
        artifact_id="browser-001",
        artifact_type=ArtifactType.BROWSER_DIR,
        capability=capability,
        output_dir=tmp_path / "out",
        browser_decryption=decryption,
    )
    spec = load_catalog().get(capability)
    assert spec is not None
    runner = BrowserChildTableRunner() if spec.multi_time else BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=world["artifact"])
    json_path = tmp_path / f"{capability}.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _cookies(world: dict[str, Any], values: list[tuple[str, str, bytes]], *, version: int | None) -> None:
    with closing(sqlite3.connect(world["base"] / "Default" / "Network" / "Cookies")) as db:
        db.execute("DELETE FROM cookies")
        for name, host, value in values:
            db.execute("INSERT INTO cookies VALUES (1, ?, ?, '', ?, '/', 0, 1, 1, 2, 0)", (host, name, value))
        if version is not None:
            db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
            db.execute("INSERT INTO meta VALUES ('version', ?)", (str(version),))
        db.commit()


def _by_name(rows: list[dict[str, Any]], key: str = "name") -> dict[str, dict[str, Any]]:
    return {row[key]: row for row in rows}


def _codes(context: RunContext) -> dict[str, str]:
    return {warning.split(":", 1)[0]: warning for warning in context.warnings}


def test_a_v10_cookie_of_a_database_before_version_24_is_decrypted_beside_its_ciphertext(world: dict[str, Any]) -> None:
    sealed = _seal(b"v10", BROWSER_KEY, b"session-token")
    _cookies(world, [("sid", HOST, sealed)], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {"session-token"}
    assert {row["encrypted_value"] for row in rows} == {sealed.hex()}
    assert context.warnings == []


def test_a_v20_cookie_opens_with_the_app_bound_key(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"app-bound"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {"app-bound"}
    assert context.warnings == []


def test_from_version_24_the_host_hash_is_checked_and_removed(world: dict[str, Any]) -> None:
    values = [
        ("v10", HOST, _seal(b"v10", BROWSER_KEY, _host_bound("bound-10"))),
        ("v20", HOST, _seal(b"v20", APP_KEY, _host_bound("bound-20"))),
    ]
    _cookies(world, values, version=24)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {name: row["decrypted_value"] for name, row in _by_name(rows).items()} == {"v10": "bound-10", "v20": "bound-20"}
    assert context.warnings == []


def test_a_host_hash_of_another_host_stores_no_value(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, _seal(b"v10", BROWSER_KEY, _host_bound("moved", ".other.test")))], version=24)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {None}
    assert "reason=host_hash" in _codes(context)[FAILED]


def test_from_version_24_a_value_without_a_host_hash_stores_nothing(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, _seal(b"v10", BROWSER_KEY, b"no-hash-here"))], version=24)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {None}
    assert "reason=host_hash" in _codes(context)[FAILED]


def test_a_login_password_and_a_card_number_are_decrypted(world: dict[str, Any]) -> None:
    with closing(sqlite3.connect(world["base"] / "Default" / "Login Data")) as db:
        db.execute("UPDATE logins SET password_value = ?", (_seal(b"v10", BROWSER_KEY, b"hunter2"),))
        db.commit()
    with closing(sqlite3.connect(world["base"] / "Default" / "Web Data")) as db:
        db.execute("UPDATE credit_cards SET card_number_encrypted = ?", (_seal(b"v20", APP_KEY, b"4111111111111111"),))
        db.commit()

    _, logins = _run(world, "chromium_logins", world["decryption"])
    cards_context, cards = _run(world, "chromium_credit_cards", world["decryption"])

    assert {row["decrypted_password"] for row in logins if row["password_value"]} == {"hunter2"}
    assert {row["decrypted_card_number"] for row in cards} == {"4111111111111111"}
    assert cards_context.warnings == []


def test_an_empty_encrypted_value_is_nothing_to_open_and_no_warning(world: dict[str, Any]) -> None:
    with closing(sqlite3.connect(world["base"] / "Default" / "Login Data")) as db:
        db.execute("UPDATE logins SET password_value = x''")
        db.commit()

    context, rows = _run(world, "chromium_logins", world["decryption"])

    assert {row["decrypted_password"] for row in rows} == {None}
    assert context.warnings == []


def test_without_secrets_nothing_is_attempted_and_the_column_is_null(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, _seal(b"v10", BROWSER_KEY, b"secret"))], version=23)

    context, rows = _run(world, "chromium_cookies", None)

    assert {row["decrypted_value"] for row in rows} == {None}
    assert context.warnings == []


@pytest.mark.parametrize("sealing", ["domain", "domain10"])
def test_a_domain_account_opens_with_its_nt_hash_or_its_password_and_not_with_a_wrong_hash(world: dict[str, Any], sealing: str) -> None:
    sha1_or_domain = hash_key(SID, nt_hash(PASSWORD)) if sealing == "domain" else domain_key(SID, nt_hash(PASSWORD))
    _, resealed = master_key_file(USER_MASTER, sha1_or_domain, guid=world["user_guid"])
    protect = world["dpapi"] / "Users" / "alice" / "AppData" / "Roaming" / "Microsoft" / "Protect" / SID
    (protect / world["user_guid"]).write_bytes(resealed)
    _cookies(world, [("sid", HOST, _seal(b"v10", BROWSER_KEY, b"secret"))], version=23)
    folders = ({"alice": "alice"}, {"alice": ("Users/alice",)})
    dpapi = world["decryption"].dpapi_dir

    by_hash = _run(world, "chromium_cookies", BrowserDecryption(dpapi, {"alice": UserSecret(None, None, nt_hash(PASSWORD).hex())}, *folders))
    by_password = _run(world, "chromium_cookies", BrowserDecryption(dpapi, {"alice": UserSecret(PASSWORD)}, *folders))
    wrong = _run(world, "chromium_cookies", BrowserDecryption(dpapi, {"alice": UserSecret(None, None, "00" * 16)}, *folders))
    sha1_only = _run(
        world,
        "chromium_cookies",
        BrowserDecryption(dpapi, {"alice": UserSecret(None, hashlib.sha1(PASSWORD.encode("utf-16-le")).hexdigest())}, *folders),  # noqa: S324
    )

    assert {row["decrypted_value"] for row in by_hash[1]} == {"secret"}
    assert {row["decrypted_value"] for row in by_password[1]} == {"secret"}
    assert {row["decrypted_value"] for row in wrong[1]} == {None}
    assert {row["decrypted_value"] for row in sha1_only[1]} == {None}
    assert [warning.split(":", 1)[0] for warning in wrong[0].warnings] == ["W_BROWSER_DECRYPTION_KEY_UNAVAILABLE"]
    assert nt_hash(PASSWORD).hex() not in "".join(wrong[0].warnings)


def test_a_wrong_password_leaves_the_ciphertext_and_reports_no_key(world: dict[str, Any]) -> None:
    sealed = _seal(b"v10", BROWSER_KEY, b"secret")
    _cookies(world, [("sid", HOST, sealed)], version=23)
    wrong = BrowserDecryption(
        world["decryption"].dpapi_dir, {"alice": UserSecret("not the password")}, {"alice": "alice"}, {"alice": ("Users/alice",)}
    )

    context, rows = _run(world, "chromium_cookies", wrong)

    assert {(row["decrypted_value"], row["encrypted_value"]) for row in rows} == {(None, sealed.hex())}
    assert "reason=no_master_key" in _codes(context)[KEY]


def test_a_user_the_secrets_do_not_name_has_no_key(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, _seal(b"v10", BROWSER_KEY, b"secret"))], version=23)
    nobody = BrowserDecryption(world["decryption"].dpapi_dir, {}, {}, {})

    context, rows = _run(world, "chromium_cookies", nobody)

    assert {row["decrypted_value"] for row in rows} == {None}
    assert "reason=no_user_secret" in _codes(context)[KEY]


def test_no_key_material_artifact_is_reported_with_its_reason(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, _seal(b"v10", BROWSER_KEY, b"secret"))], version=23)
    absent = BrowserDecryption(None, {"alice": UserSecret(PASSWORD)}, {"alice": "alice"}, {}, unavailable="ambiguous_dpapi_artifact")

    context, _ = _run(world, "chromium_cookies", absent)

    assert "reason=ambiguous_dpapi_artifact" in _codes(context)[KEY]


def test_the_v10_key_still_works_when_the_machine_key_material_is_missing(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_dpapi, "system_credentials", lambda _dir: None)
    _cookies(world, [("a", HOST, _seal(b"v10", BROWSER_KEY, b"ten")), ("b", HOST, _seal(b"v20", APP_KEY, b"twenty"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {name: row["decrypted_value"] for name, row in _by_name(rows).items()} == {"a": "ten", "b": None}
    assert "reason=no_local_state_key" in _codes(context)[KEY]


def test_an_unknown_prefix_is_unsupported(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, b"v11" + NONCE + b"x" * 20)], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {None}
    assert "reason=unsupported_prefix" in _codes(context)[UNSUPPORTED]


def test_a_tampered_tag_and_a_non_text_plaintext_store_no_value(world: dict[str, Any]) -> None:
    tampered = bytearray(_seal(b"v10", BROWSER_KEY, b"secret"))
    tampered[-1] ^= 1
    _cookies(world, [("tampered", HOST, bytes(tampered)), ("binary", HOST, _seal(b"v10", BROWSER_KEY, b"\xff\xfe\x00"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {None}
    assert any("reason=authentication" in w for w in context.warnings)
    assert any("reason=not_utf8" in w for w in context.warnings)


def test_no_warning_carries_a_password_a_key_or_a_value(world: dict[str, Any]) -> None:
    _cookies(world, [("sid", HOST, b"v11junk"), ("two", HOST, _seal(b"v10", BROWSER_KEY, b"\xff"))], version=23)
    wrong = BrowserDecryption(world["decryption"].dpapi_dir, {"alice": UserSecret(PASSWORD)}, {"alice": "alice"}, {"alice": ("Users/alice",)})

    context, _ = _run(world, "chromium_cookies", wrong)

    text = " ".join(context.warnings)
    for secret in (PASSWORD, BROWSER_KEY.hex(), APP_KEY.hex(), USER_MASTER.hex(), "b31c6e24"):
        assert secret not in text


def _set_v20_content(world: dict[str, Any], content: bytes) -> None:
    """Rewrite Local State's app-bound key as the real user + SYSTEM DPAPI layers around an envelope holding ``content``."""
    envelope = struct.pack("<I", 4) + b"vali" + struct.pack("<I", len(content)) + content
    inner = dpapi_blob(envelope, USER_MASTER, guid=world["user_guid"])
    outer = dpapi_blob(inner, SYSTEM_MASTER, guid=world["system_guid"])
    path = world["base"] / "Local State"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["os_crypt"]["app_bound_encrypted_key"] = b64encode(b"APPB" + outer).decode()
    path.write_text(json.dumps(document), encoding="utf-8")


def test_an_authenticated_envelope_with_an_unknown_flag_is_unsupported_not_a_missing_key(world: dict[str, Any]) -> None:
    _set_v20_content(world, b"\x04" + b"\x00" * 60)
    _cookies(world, [("a", HOST, _seal(b"v20", APP_KEY, b"x")), ("b", HOST, _seal(b"v10", BROWSER_KEY, b"ten"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {name: row["decrypted_value"] for name, row in _by_name(rows).items()} == {"a": None, "b": "ten"}
    assert "reason=unsupported_flag" in _codes(context)[UNSUPPORTED]
    assert KEY not in _codes(context)


def test_a_local_state_that_is_a_link_out_of_the_artifact_gives_no_key(world: dict[str, Any]) -> None:
    sealed = _seal(b"v10", BROWSER_KEY, b"secret")
    _cookies(world, [("sid", HOST, sealed)], version=23)
    local_state = world["base"] / "Local State"
    outside = world["tmp"] / "outside-Local-State"
    outside.write_bytes(local_state.read_bytes())
    local_state.unlink()
    local_state.symlink_to(outside)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {(row["decrypted_value"], row["encrypted_value"]) for row in rows} == {(None, sealed.hex())}
    assert "reason=no_local_state_key" in _codes(context)[KEY]


@pytest.mark.parametrize("which", ["user", "system"])
def test_a_master_key_file_that_is_a_link_out_of_the_key_material_is_not_read(world: dict[str, Any], which: str) -> None:
    sealed = _seal(b"v10", BROWSER_KEY, b"secret")
    _cookies(world, [("sid", HOST, sealed)], version=23)
    dpapi = world["dpapi"]
    if which == "user":
        folder = dpapi / "Users" / "alice" / "AppData" / "Roaming" / "Microsoft" / "Protect" / SID
        guid = world["user_guid"]
    else:
        folder = dpapi / "Windows" / "System32" / "Microsoft" / "Protect" / "S-1-5-18"
        guid = world["system_guid"]
    original = next(path for path in folder.iterdir() if path.name.lower() == guid.lower())
    outside = world["tmp"] / f"outside-{which}"
    outside.write_bytes(original.read_bytes())
    original.unlink()
    original.symlink_to(outside)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    if which == "user":
        assert {row["decrypted_value"] for row in rows} == {None}
        assert "reason=no_master_key" in _codes(context)[KEY]
    else:
        # The v10 key needs only the user's master key; the SYSTEM link costs the app-bound key and nothing else.
        assert {row["decrypted_value"] for row in rows} == {"secret"}


# ----------------------------------------------------------------------
# Firefox logins.json (key4.db, ADR-0120)
# ----------------------------------------------------------------------

MASTER = bytes(range(32))
PRIMARY = "primary password"  # noqa: S105 -- a made-up primary password
FIREFOX_PROFILE = "alice/AppData/Roaming/Mozilla/Firefox/Profiles/abcd.default"


@pytest.fixture
def firefox_world(tmp_path: Path) -> dict[str, Any]:
    artifact = tmp_path / "artifact"
    profile = fx.firefox_profile(artifact / "alice" / fx.FIREFOX_ROOT / "Profiles" / "abcd.default")
    fx.firefox_logins_json(profile / "logins.json")
    key4_db(profile / "key4.db", PRIMARY, MASTER)
    return {"tmp": tmp_path, "artifact": artifact, "profile": profile, "base": profile}


def _logins(world: dict[str, Any], username: str | None, password: str | None) -> None:
    path = world["profile"] / "logins.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    login = document["logins"][0]
    login["encryptedUsername"] = nss_cbc_value(username.encode(), MASTER) if username is not None else ""
    login["encryptedPassword"] = nss_cbc_value(password.encode(), MASTER) if password is not None else ""
    path.write_text(json.dumps(document), encoding="utf-8")


def _firefox_decryption(password: str | None = PRIMARY, *, profile: str = FIREFOX_PROFILE) -> BrowserDecryption:
    return BrowserDecryption(None, {}, {}, {}, {profile: FirefoxSecret(password)} if password is not None else {})


def test_firefox_logins_are_decrypted_beside_their_ciphertext(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "alice@example.test", "p4ssw0rd")

    context, rows = _run(firefox_world, "firefox_logins", _firefox_decryption())

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {("alice@example.test", "p4ssw0rd")}
    assert all(row["encrypted_username"] and row["encrypted_password"] for row in rows)
    assert context.warnings == []


def test_an_empty_primary_password_is_a_password(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    profile = fx.firefox_profile(artifact / "alice" / fx.FIREFOX_ROOT / "Profiles" / "abcd.default")
    fx.firefox_logins_json(profile / "logins.json")
    key4_db(profile / "key4.db", "", MASTER)
    world = {"tmp": tmp_path, "artifact": artifact, "profile": profile}
    _logins(world, "u", "p")

    context, rows = _run(world, "firefox_logins", _firefox_decryption(""))

    assert {row["decrypted_password"] for row in rows} == {"p"}
    assert context.warnings == []


def test_firefox_logins_without_secrets_are_not_decrypted_and_raise_no_warning(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "u", "p")

    context, rows = _run(firefox_world, "firefox_logins", None)

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {(None, None)}
    assert context.warnings == []


def test_a_wrong_primary_password_leaves_the_ciphertext(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "u", "p")

    context, rows = _run(firefox_world, "firefox_logins", _firefox_decryption("wrong"))

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {(None, None)}
    assert all(row["encrypted_password"] for row in rows)
    assert "reason=no_master_key" in _codes(context)[KEY]


def test_a_profile_the_secrets_do_not_name_has_no_key(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "u", "p")

    context, rows = _run(firefox_world, "firefox_logins", _firefox_decryption(profile="bob/other"))

    assert {row["decrypted_password"] for row in rows} == {None}
    assert "reason=no_profile_secret" in _codes(context)[KEY]


def test_a_firefox_value_that_does_not_open_stores_nothing_and_the_rest_continue(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "u", "p")
    path = firefox_world["profile"] / "logins.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["logins"][0]["encryptedPassword"] = b64encode(b"not an nss value").decode()
    path.write_text(json.dumps(document), encoding="utf-8")

    context, rows = _run(firefox_world, "firefox_logins", _firefox_decryption())

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {("u", None)}
    assert "reason=authentication" in _codes(context)[FAILED]


def test_no_firefox_warning_carries_the_primary_password_or_a_value(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "secret-user", "secret-pass")

    context, _ = _run(firefox_world, "firefox_logins", _firefox_decryption("wrong"))

    text = " ".join(context.warnings)
    for secret in (PRIMARY, "wrong", "secret-user", "secret-pass", MASTER.hex()):
        assert secret not in text


def _gcm_value_without_a_tag(plain: bytes, *, v10_prefix: bool) -> str:
    """A value in the AES-GCM layout that ``dissect.target`` opens without checking any tag: nothing in it authenticates."""
    nonce = b"G" * 12
    body = AES.new(MASTER, AES.MODE_GCM, nonce=nonce).encrypt(pad(plain, 16))
    if v10_prefix:
        return b64encode(b"v10" + CKA_ID + nonce + body).decode()
    structure = _der_sequence(
        core.OctetString(CKA_ID).dump(),
        _der_sequence(core.OctetString(b"\x00").dump(), core.OctetString(nonce).dump()),
        core.OctetString(body).dump(),
    )
    return b64encode(structure).decode()


@pytest.mark.parametrize("v10_prefix", [True, False])
def test_an_aes_gcm_value_is_never_opened_because_nothing_in_it_authenticates(firefox_world: dict[str, Any], v10_prefix: bool) -> None:
    _logins(firefox_world, "u", "p")
    path = firefox_world["profile"] / "logins.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["logins"][0]["encryptedPassword"] = _gcm_value_without_a_tag(b"untagged-synthetic-value", v10_prefix=v10_prefix)
    path.write_text(json.dumps(document), encoding="utf-8")

    context, rows = _run(firefox_world, "firefox_logins", _firefox_decryption())

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {("u", None)}
    assert "reason=unsupported_format" in _codes(context)[UNSUPPORTED]
    assert "untagged-synthetic-value" not in " ".join(context.warnings)


def test_a_key4_db_that_is_a_link_out_of_the_artifact_is_not_read(firefox_world: dict[str, Any]) -> None:
    _logins(firefox_world, "u", "p")
    key4 = firefox_world["profile"] / "key4.db"
    outside = firefox_world["tmp"] / "outside-key4.db"
    outside.write_bytes(key4.read_bytes())
    key4.unlink()
    key4.symlink_to(outside)

    context, rows = _run(firefox_world, "firefox_logins", _firefox_decryption())

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {(None, None)}
    assert all(row["encrypted_password"] for row in rows)
    assert "reason=no_master_key" in _codes(context)[KEY]


# ----------------------------------------------------------------------
# Chromium session files, version 5 (SNSS with one OSCrypt ciphertext per command, ADR-0120)
# ----------------------------------------------------------------------

NAVIGATIONS, COMMANDS = "chromium_session_navigations", "chromium_session_commands"


def _plain(command: bytes) -> bytes:
    """The bytes a version 5 command seals: its id and contents (``sn.command`` is size, id, contents)."""
    return command[2:]


def _sealed_command(command: bytes, *, prefix: bytes = b"v10", key: bytes = BROWSER_KEY, tamper: bool = False) -> bytes:
    sealed = bytearray(_seal(prefix, key, _plain(command)))
    if tamper:
        sealed[-1] ^= 1
    return struct.pack("<I", len(sealed)) + bytes(sealed)


def _session_v5(world: dict[str, Any], *entries: bytes, name: str = "Session_1") -> Path:
    path = world["base"] / "Default" / "Sessions_Encrypted" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sn.snss(version=5) + b"".join(entries))
    return path


def _nav(url: str = "https://example.test/a") -> bytes:
    return sn.command(6, sn.navigation_pickle(url=url))


def test_a_version_5_session_is_read_with_the_profiles_key(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav("https://example.test/a")), _sealed_command(_nav("https://example.test/b"), prefix=b"v20", key=APP_KEY))

    context, rows = _run(world, NAVIGATIONS, world["decryption"])

    assert [row["url"] for row in sorted(rows, key=lambda row: row["row_id"])] == ["https://example.test/a", "https://example.test/b"]
    assert {row["db_version"] for row in rows} == {"5"}
    assert {row["file_kind"] for row in rows} == {"session"}
    assert context.warnings == []


def _state_nav(url: str, state: bytes) -> bytes:
    return sn.command(6, sn.navigation_pickle(url=url, page_state=state))


@pytest.mark.parametrize("capability", ["chromium_session_frames", "chromium_session_form_controls"])
def test_a_version_5_session_gives_frames_and_form_controls_with_the_profiles_key_and_none_without_it(world: dict[str, Any], capability: str) -> None:
    form = ps.form_state([("key", [("user", "text", ["alice"]), ("pass", "password", ["hunter2"])])])
    state = ps.modern(33, ps.FrameSpec(url="https://example.test/login", document_state=form))
    _session_v5(
        world,
        _sealed_command(_state_nav("https://example.test/login", state)),
        _sealed_command(_state_nav("https://example.test/b", ps.legacy(25, ps.FrameSpec(url="https://example.test/b"))), prefix=b"v20", key=APP_KEY),
    )

    opened_context, opened = _run(world, capability, world["decryption"])
    closed_context, closed = _run(world, capability, None)

    assert opened_context.warnings == []
    if capability == "chromium_session_frames":
        assert [(row["url"], row["db_version"]) for row in sorted(opened, key=lambda row: row["row_id"])] == [
            ("https://example.test/login", "5"),
            ("https://example.test/b", "5"),
        ]
    else:
        assert [(row["name"], row["value"]) for row in opened] == [("user", "alice"), ("pass", "hunter2")]
    # Without secrets the file is reported as encrypted, as for the navigations, and makes no row.
    assert closed == []
    assert [warning.split(":", 1)[0] for warning in closed_context.warnings] == ["W_BROWSER_SESSION_ENCRYPTED"]


def test_the_marker_and_the_positions_follow_the_decrypted_commands(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav("https://example.test/a")), _sealed_command(sn.marker()), _sealed_command(_nav("https://example.test/b")))

    _, rows = _run(world, NAVIGATIONS, world["decryption"])

    assert {(row["url"], row["row_id"], row["in_initial_state"]) for row in rows} == {
        ("https://example.test/a", 0, 1),
        ("https://example.test/b", 2, 0),
    }


def test_one_command_that_does_not_authenticate_is_skipped_by_its_length_and_the_rest_is_read(world: dict[str, Any]) -> None:
    _session_v5(
        world,
        _sealed_command(_nav("https://example.test/a")),
        _sealed_command(_nav("https://example.test/bad"), tamper=True),
        _sealed_command(_nav("https://example.test/c")),
    )

    context, rows = _run(world, NAVIGATIONS, world["decryption"])

    assert {(row["url"], row["row_id"]) for row in rows} == {("https://example.test/a", 0), ("https://example.test/c", 2)}
    assert "reason=authentication" in _codes(context)[FAILED]
    assert "bad" not in " ".join(context.warnings)


def test_a_version_5_session_without_secrets_is_reported_as_encrypted_and_gives_no_row(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav()))

    context, rows = _run(world, NAVIGATIONS, None)

    assert rows == []
    assert "W_BROWSER_SESSION_ENCRYPTED" in _codes(context)
    assert KEY not in _codes(context)


def test_a_version_5_session_with_secrets_that_give_no_key_has_no_row_and_a_key_warning(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav()), _sealed_command(_nav("https://example.test/b")))
    wrong = BrowserDecryption(
        world["decryption"].dpapi_dir, {"alice": UserSecret("not the password")}, {"alice": "alice"}, {"alice": ("Users/alice",)}
    )

    context, rows = _run(world, NAVIGATIONS, wrong)

    assert rows == []
    assert "reason=no_master_key" in _codes(context)[KEY]
    assert "W_BROWSER_SESSION_ENCRYPTED" not in _codes(context)


def test_a_size_that_runs_past_the_end_stops_the_file_and_keeps_the_commands_before_it(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav("https://example.test/a")), struct.pack("<I", 10_000) + b"x" * 8)

    context, rows = _run(world, NAVIGATIONS, world["decryption"])

    assert {row["url"] for row in rows} == {"https://example.test/a"}
    assert any(code == "W_BROWSER_SESSION_INVALID" for code in _codes(context))


def test_an_unknown_prefix_in_a_version_5_command_is_unsupported_and_skipped(world: dict[str, Any]) -> None:
    unknown = struct.pack("<I", 20) + b"v11" + b"x" * 17
    _session_v5(world, unknown, _sealed_command(_nav("https://example.test/a")))

    context, rows = _run(world, NAVIGATIONS, world["decryption"])

    assert {(row["url"], row["row_id"]) for row in rows} == {("https://example.test/a", 1)}
    assert "reason=unsupported_prefix" in _codes(context)[UNSUPPORTED]


def test_the_commands_capability_reads_the_decrypted_non_navigation_commands(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav()), _sealed_command(sn.closed(16, 4)))

    context, rows = _run(world, COMMANDS, world["decryption"])

    assert rows
    assert all(row["file_kind"] == "session" for row in rows)
    assert context.warnings == []


# ----------------------------------------------------------------------
# BRW-053: the pieces the runner has to carry together
# ----------------------------------------------------------------------


def _flag_3_content(key: bytes, ksp_key: bytes) -> bytes:
    constants = windows_dpapi.CHROME_ELEVATION_CONSTANTS
    gcm_key = b"\x77" * 32
    wrapped = AES.new(ksp_key, AES.MODE_CBC, iv=bytes(16)).encrypt(bytes(a ^ b for a, b in zip(gcm_key, constants.xor_key, strict=True)))
    ciphertext, tag = AES.new(gcm_key, AES.MODE_GCM, nonce=NONCE).encrypt_and_digest(key)
    return b"\x03" + wrapped + NONCE + ciphertext + tag


def test_flag_3_opens_with_the_one_ksp_key_file_that_authenticates_among_several(world: dict[str, Any]) -> None:
    right, decoy = b"R" * 32, b"D" * 32
    _set_v20_content(world, _flag_3_content(APP_KEY, right))
    keys = world["dpapi"] / "Windows" / "ServiceProfiles" / "LocalService" / "AppData" / "Roaming" / "Microsoft" / "Crypto" / "Keys"
    keys.mkdir(parents=True)
    for name, ksp_key in (("a-decoy", decoy), ("b-right", right)):
        blob = dpapi_blob(bcrypt_key_data_blob(ksp_key), SYSTEM_MASTER, guid=world["system_guid"], entropy=windows_dpapi.KSP_KEY_ENTROPY)
        (keys / name).write_bytes(cng_key_file(blob))
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"flag-three"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {"flag-three"}
    assert context.warnings == []


def test_the_same_profile_name_of_two_browsers_is_two_warnings(world: dict[str, Any]) -> None:
    fx.chromium_tree(world["artifact"], browser_root=fx.EDGE_ROOT)
    (world["base"] / "Local State").write_text("{}", encoding="utf-8")

    context, _ = _run(world, "chromium_cookies", world["decryption"])

    key_warnings = [warning for warning in context.warnings if warning.startswith(KEY)]
    assert len(key_warnings) == 2
    assert any("browser=chrome profile=Default" in warning for warning in key_warnings)
    assert any("browser=edge profile=Default" in warning for warning in key_warnings)


def test_the_same_profile_name_of_two_users_is_two_warnings_whether_or_not_the_secrets_name_the_user(world: dict[str, Any]) -> None:
    fx.chromium_tree(world["artifact"], user="bob")
    (world["base"] / "Local State").write_text("{}", encoding="utf-8")
    (world["artifact"] / "bob" / fx.CHROME_ROOT / "Local State").write_text("{}", encoding="utf-8")

    context, _ = _run(world, "chromium_cookies", world["decryption"])

    key_warnings = [warning for warning in context.warnings if warning.startswith(KEY)]
    assert len(key_warnings) == 2
    alice = next(warning for warning in key_warnings if "user=alice " in warning)
    bob = next(warning for warning in key_warnings if "user=bob " in warning)
    assert "browser=chrome profile=Default" in alice
    assert "browser=chrome profile=Default" in bob
    assert "reason=no_local_state_key" in alice
    assert "reason=no_user_secret" in bob


def test_secrets_and_keys_reach_no_output_and_the_plaintext_only_its_own_column(world: dict[str, Any]) -> None:
    plain, sealed = "plaintext-marker-7f3a", _seal(b"v10", BROWSER_KEY, b"plaintext-marker-7f3a")
    _cookies(world, [("sid", HOST, sealed)], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    for secret in (PASSWORD.encode(), BROWSER_KEY, APP_KEY, USER_MASTER, SYSTEM_MASTER, BROWSER_KEY.hex().encode(), USER_MASTER.hex().encode()):
        for path in (path for path in world["tmp"].rglob("*") if path.is_file() and "artifact" not in path.relative_to(world["tmp"]).parts[:1]):
            if path.is_relative_to(world["dpapi"]):
                continue
            assert secret not in path.read_bytes(), (path, secret)
        assert secret.decode("latin-1") not in " ".join(context.warnings)
    for row in rows:
        others = {name: value for name, value in row.items() if name != "decrypted_value"}
        assert plain not in json.dumps(others)
        assert row["decrypted_value"] == plain
        assert row["encrypted_value"] == sealed.hex()


def test_an_edge_app_bound_key_padded_with_zero_bytes_and_holding_the_bare_key_opens_a_v20_cookie(world: dict[str, Any]) -> None:
    """Microsoft Edge stores a 32-byte key with no flag and pads the outer DPAPI blob with zero bytes (ADR-0121)."""
    edge_key = bytes(range(70, 102))
    envelope = struct.pack("<I", 4) + b"vali" + struct.pack("<I", len(edge_key)) + edge_key
    inner = dpapi_blob(envelope, USER_MASTER, guid=world["user_guid"])
    outer = dpapi_blob(inner, SYSTEM_MASTER, guid=world["system_guid"]) + bytes(582)
    path = world["base"] / "Local State"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["os_crypt"]["app_bound_encrypted_key"] = b64encode(b"APPB" + outer).decode()
    path.write_text(json.dumps(document), encoding="utf-8")
    _cookies(world, [("sid", HOST, _seal(b"v20", edge_key, _host_bound("edge-value")))], version=24)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {"edge-value"}
    assert context.warnings == []


# ----------------------------------------------------------------------
# Keys given in the secrets file (ADR-0128)
# ----------------------------------------------------------------------

NSS_KEY_24 = bytes(range(1, 25))


def _given_nss(key: bytes | None) -> BrowserDecryption:
    return BrowserDecryption(None, {}, {}, {}, {FIREFOX_PROFILE: FirefoxSecret(None, key)})


def _two_logins(world: dict[str, Any], values: list[tuple[str, str, bytes]]) -> None:
    """Replace the profile's logins by ``values`` (username, password, key they are sealed with)."""
    path = world["profile"] / "logins.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    template = document["logins"][0]
    document["logins"] = [
        {**template, "id": number, "encryptedUsername": nss_cbc_value(user.encode(), key), "encryptedPassword": nss_cbc_value(password.encode(), key)}
        for number, (user, password, key) in enumerate(values, start=1)
    ]
    path.write_text(json.dumps(document), encoding="utf-8")


def test_a_given_nss_key_opens_the_values_without_key4_db_and_marks_the_rows_as_unverified(firefox_world: dict[str, Any]) -> None:
    _two_logins(firefox_world, [("alice", "p1", MASTER), ("bob", "p2", MASTER)])
    (firefox_world["profile"] / "key4.db").unlink()

    context, given = _run(firefox_world, "firefox_logins", _given_nss(MASTER))
    _, primary = _run(firefox_world, "firefox_logins", None)

    assert context.warnings == []
    assert {(row["decrypted_username"], row["decrypted_password"], row["decrypted_with_unverified_key"]) for row in given} == {
        ("alice", "p1", 1),
        ("bob", "p2", 1),
    }
    # The ciphertext stays beside the plaintext, and a run without secrets leaves the column null.
    assert all(row["encrypted_password"] for row in given)
    assert {row["decrypted_with_unverified_key"] for row in primary} == {None}


def test_a_24_byte_nss_key_is_a_key(firefox_world: dict[str, Any]) -> None:
    path = firefox_world["profile"] / "logins.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["logins"][0]["encryptedUsername"] = nss_3des_value(b"u", NSS_KEY_24)
    document["logins"][0]["encryptedPassword"] = nss_3des_value(b"p", NSS_KEY_24)
    path.write_text(json.dumps(document), encoding="utf-8")

    _, rows = _run(firefox_world, "firefox_logins", _given_nss(NSS_KEY_24))

    assert {(row["decrypted_username"], row["decrypted_with_unverified_key"]) for row in rows} == {("u", 1)}


def test_a_row_opened_with_the_primary_password_is_marked_verified(firefox_world: dict[str, Any]) -> None:
    _two_logins(firefox_world, [("alice", "p1", MASTER)])

    _, rows = _run(firefox_world, "firefox_logins", _firefox_decryption())

    assert {(row["decrypted_username"], row["decrypted_with_unverified_key"]) for row in rows} == {("alice", 0)}


def test_a_wrong_nss_key_decrypts_no_value_of_the_profile(firefox_world: dict[str, Any]) -> None:
    _two_logins(firefox_world, [("alice", "p1", MASTER), ("bob", "p2", MASTER)])

    context, rows = _run(firefox_world, "firefox_logins", _given_nss(bytes(32)))

    assert {(row["decrypted_username"], row["decrypted_password"], row["decrypted_with_unverified_key"]) for row in rows} == {(None, None, None)}
    assert [warning.split(":", 1)[0] for warning in context.warnings] == ["W_BROWSER_DECRYPTION_FAILED"]
    assert "reason=authentication" in context.warnings[0]
    assert bytes(32).hex() not in context.warnings[0]


def test_a_key_that_opens_only_some_values_is_not_the_profiles_key(firefox_world: dict[str, Any]) -> None:
    other = bytes(range(100, 132))
    _two_logins(firefox_world, [("alice", "p1", MASTER), ("bob", "p2", other)])

    _, rows = _run(firefox_world, "firefox_logins", _given_nss(MASTER))

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {(None, None)}


def test_empty_values_and_a_value_in_the_aes_gcm_layout_do_not_decide_the_nss_key(firefox_world: dict[str, Any]) -> None:
    _two_logins(firefox_world, [("alice", "p1", MASTER), ("", "p2", MASTER)])
    path = firefox_world["profile"] / "logins.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["logins"][1]["encryptedUsername"] = ""
    document["logins"][1]["encryptedPassword"] = _gcm_value_without_a_tag(b"untagged-synthetic-value", v10_prefix=True)
    path.write_text(json.dumps(document), encoding="utf-8")

    context, rows = _run(firefox_world, "firefox_logins", _given_nss(MASTER))

    assert {(row["decrypted_username"], row["decrypted_password"]) for row in rows} == {("alice", "p1"), (None, None)}
    assert "reason=unsupported_format" in " ".join(context.warnings)


CHROME_ROOT = f"alice/{fx.CHROME_ROOT}"


def _values_of(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {row["name"]: row["decrypted_value"] for row in rows}


def _both_cookies(world: dict[str, Any]) -> None:
    _cookies(world, [("v10", HOST, _seal(b"v10", BROWSER_KEY, b"ten")), ("v20", HOST, _seal(b"v20", APP_KEY, b"twenty"))], version=23)


def _given(
    world: dict[str, Any], *, user: dict[str, bytes] | None = None, system: dict[str, bytes] | None = None, dpapi: bool = False
) -> BrowserDecryption:
    """The inputs of a run whose secrets give master keys, and a key-material set only when ``dpapi``; the user has no password."""
    base = world["decryption"]
    return BrowserDecryption(
        base.dpapi_dir if dpapi else None,
        {"alice": UserSecret(None, None, None, user)},
        {"alice": "alice"},
        {"alice": ("Users/alice",)} if dpapi else {},
        system_master_keys=system or {},
        unavailable=None if dpapi else "no_dpapi_artifact",
    )


@pytest.mark.parametrize("form", ["master key", "its SHA-1"])
def test_given_master_keys_open_v10_and_v20_without_any_key_material_or_password(world: dict[str, Any], form: str) -> None:
    _both_cookies(world)
    keys = (USER_MASTER, SYSTEM_MASTER) if form == "master key" else (hashlib.sha1(USER_MASTER).digest(), hashlib.sha1(SYSTEM_MASTER).digest())  # noqa: S324

    context, rows = _run(world, "chromium_cookies", _given(world, user={world["user_guid"]: keys[0]}, system={world["system_guid"]: keys[1]}))

    assert _values_of(rows) == {"v10": "ten", "v20": "twenty"}
    assert context.warnings == []


def test_given_user_master_keys_alone_open_v10_but_not_v20(world: dict[str, Any]) -> None:
    _both_cookies(world)

    context, rows = _run(world, "chromium_cookies", _given(world, user={world["user_guid"]: USER_MASTER}))

    assert _values_of(rows) == {"v10": "ten", "v20": None}
    assert [warning.split(":", 1)[0] for warning in context.warnings] == [KEY]


def test_a_wrong_given_master_key_opens_nothing_and_says_there_is_no_key_from_local_state(world: dict[str, Any]) -> None:
    _both_cookies(world)

    context, rows = _run(world, "chromium_cookies", _given(world, user={world["user_guid"]: bytes(64)}, system={world["system_guid"]: SYSTEM_MASTER}))

    assert _values_of(rows) == {"v10": None, "v20": None}
    assert "reason=no_local_state_key" in _codes(context)[KEY]
    assert bytes(64).hex() not in " ".join(context.warnings)


def test_a_derived_master_key_wins_over_a_given_one_for_the_same_guid(world: dict[str, Any]) -> None:
    _both_cookies(world)
    decryption = world["decryption"]
    wrong = {**decryption.windows_users["alice"]._asdict(), "dpapi_master_keys": {world["user_guid"]: bytes(64)}}

    context, rows = _run(
        world,
        "chromium_cookies",
        BrowserDecryption(decryption.dpapi_dir, {"alice": UserSecret(**wrong)}, decryption.user_folders, decryption.dpapi_folders),
    )

    assert _values_of(rows) == {"v10": "ten", "v20": "twenty"}
    assert context.warnings == []


def test_given_master_keys_and_a_password_work_together_for_different_guids(world: dict[str, Any]) -> None:
    _both_cookies(world)
    decryption = world["decryption"]
    # The system store comes from the key-material set (derived); the user's master key is given, and the password is for nothing here.
    secret = UserSecret("not the password", None, None, {world["user_guid"]: USER_MASTER})

    context, rows = _run(
        world, "chromium_cookies", BrowserDecryption(decryption.dpapi_dir, {"alice": secret}, decryption.user_folders, decryption.dpapi_folders)
    )

    assert _values_of(rows) == {"v10": "ten", "v20": "twenty"}
    assert context.warnings == []


def test_given_browser_keys_open_both_kinds_with_no_user_no_master_key_and_no_key_material(world: dict[str, Any]) -> None:
    _both_cookies(world)
    given = BrowserDecryption(None, {}, {}, {}, chromium_browsers={CHROME_ROOT: ChromiumKeys(BROWSER_KEY, APP_KEY)}, unavailable="no_dpapi_artifact")

    context, rows = _run(world, "chromium_cookies", given)

    assert _values_of(rows) == {"v10": "ten", "v20": "twenty"}
    assert context.warnings == []


def test_one_given_browser_key_leaves_the_other_to_be_derived(world: dict[str, Any]) -> None:
    _both_cookies(world)
    decryption = world["decryption"]
    given = BrowserDecryption(
        decryption.dpapi_dir,
        {"alice": UserSecret(PASSWORD)},
        decryption.user_folders,
        decryption.dpapi_folders,
        chromium_browsers={CHROME_ROOT: ChromiumKeys(None, APP_KEY)},
    )
    only_v20 = BrowserDecryption(None, {}, {}, {}, chromium_browsers={CHROME_ROOT: ChromiumKeys(None, APP_KEY)}, unavailable="no_dpapi_artifact")

    _, mixed = _run(world, "chromium_cookies", given)
    context, alone = _run(world, "chromium_cookies", only_v20)

    assert _values_of(mixed) == {"v10": "ten", "v20": "twenty"}
    assert _values_of(alone) == {"v10": None, "v20": "twenty"}
    assert "reason=no_dpapi_artifact" in _codes(context)[KEY]


def test_a_wrong_given_browser_key_is_an_authentication_failure_and_is_not_printed(world: dict[str, Any]) -> None:
    _both_cookies(world)
    wrong = ChromiumKeys(bytes(32), bytes(range(7, 39)))

    context, rows = _run(world, "chromium_cookies", BrowserDecryption(None, {}, {}, {}, chromium_browsers={CHROME_ROOT: wrong}, unavailable="x"))

    assert _values_of(rows) == {"v10": None, "v20": None}
    assert "reason=authentication" in _codes(context)[FAILED]
    assert not any(secret.hex() in " ".join(context.warnings) for secret in wrong)


def test_a_given_v20_key_makes_flag_3_need_no_key_files(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_dpapi, "ksp_keys", lambda *_args: pytest.fail("the key files are not read when the app-bound key is given"))
    _both_cookies(world)
    given = BrowserDecryption(world["decryption"].dpapi_dir, {}, {}, {}, chromium_browsers={CHROME_ROOT: ChromiumKeys(None, APP_KEY)})

    _, rows = _run(world, "chromium_cookies", given)

    assert _values_of(rows)["v20"] == "twenty"


def test_given_keys_open_a_version_5_session_file(world: dict[str, Any]) -> None:
    _session_v5(world, _sealed_command(_nav("https://example.test/given")))
    given = BrowserDecryption(None, {}, {}, {}, chromium_browsers={CHROME_ROOT: ChromiumKeys(BROWSER_KEY, None)}, unavailable="no_dpapi_artifact")

    context, rows = _run(world, NAVIGATIONS, given)

    assert [row["url"] for row in rows] == ["https://example.test/given"]
    assert context.warnings == []


# ----------------------------------------------------------------------
# BRW-070: encrypted and account bookmarks (ADR-0147)
# ----------------------------------------------------------------------

BOOKMARKS = "chromium_bookmarks"
BOOKMARK_MARKER = "checksum-only-the-plaintext-document-has"


def _bookmarks_document(label: str, marker: str = "00") -> dict[str, Any]:
    """A bookmarks file with one URL node, ``https://<label>.test/``; ``marker`` is a document-level value no row carries."""
    bar = {
        "children": [
            {"date_added": str(fx.WEBKIT_TRAP), "guid": f"g-{label}", "id": "5", "name": label, "type": "url", "url": f"https://{label}.test/"}
        ],
        "date_added": "0",
        "id": "1",
        "name": "Bar",
        "type": "folder",
    }
    other = {"children": [], "date_added": "0", "id": "2", "name": "Other", "type": "folder"}
    return {"checksum": marker, "roots": {"bookmark_bar": bar, "other": other}, "version": 1}


def _put_plain(world: dict[str, Any], name: str, label: str) -> None:
    (world["base"] / "Default" / name).write_text(json.dumps(_bookmarks_document(label), indent=3), encoding="utf-8")


def _put_encrypted(world: dict[str, Any], name: str, label: str, *, prefix: bytes = b"v10", key: bytes = BROWSER_KEY, marker: str = "00") -> bytes:
    sealed = _seal(prefix, key, json.dumps(_bookmarks_document(label, marker), indent=3).encode())
    (world["base"] / "Default" / name).write_bytes(sealed)
    return sealed


def _bookmark_urls(rows: list[dict[str, Any]]) -> dict[str, set[str]]:
    """The URLs of the bookmark nodes by the file name they came from."""
    found: dict[str, set[str]] = {}
    for row in rows:
        if row["type"] == "url":
            found.setdefault(row["source_file"].rsplit("/", 1)[-1], set()).add(row["url"])
    return found


def test_every_plaintext_bookmark_file_gives_rows_told_apart_by_source_file(world: dict[str, Any]) -> None:
    for name in ("Bookmarks", "Bookmarks.bak", "Bookmarks.msbak", "AccountBookmarks"):
        _put_plain(world, name, name.replace(".", "-").lower())

    context, rows = _run(world, BOOKMARKS, None)

    assert context.warnings == []
    assert _bookmark_urls(rows) == {
        "Bookmarks": {"https://bookmarks.test/"},
        "Bookmarks.bak": {"https://bookmarks-bak.test/"},
        "Bookmarks.msbak": {"https://bookmarks-msbak.test/"},
        "AccountBookmarks": {"https://accountbookmarks.test/"},
    }


@pytest.mark.parametrize(
    ("name", "prefix", "key"),
    [
        ("EncryptedBookmarks2", b"v10", BROWSER_KEY),
        ("EncryptedAccountBookmarks2", b"v20", APP_KEY),
        ("EncryptedBookmarks2.bak", b"v10", BROWSER_KEY),
        ("EncryptedBookmarks", b"v20", APP_KEY),
        ("EncryptedBookmarks.bak", b"v10", BROWSER_KEY),
        ("EncryptedAccountBookmarks", b"v10", BROWSER_KEY),
    ],
)
def test_an_encrypted_bookmark_file_is_opened_whole_with_the_profiles_key(world: dict[str, Any], name: str, prefix: bytes, key: bytes) -> None:
    _put_encrypted(world, name, "sealed", prefix=prefix, key=key)

    context, rows = _run(world, BOOKMARKS, world["decryption"])

    assert context.warnings == []
    assert _bookmark_urls(rows) == {name: {"https://sealed.test/"}}
    # The nodes are read by the rules of Bookmarks: the same columns, the same times.
    node = next(row for row in rows if row["type"] == "url")
    assert (node["name"], node["node_id"], node["root"], node["parent_id"]) == ("sealed", "5", "bookmark_bar", "1")
    assert {row["timestamp"] for row in rows if row["type"] == "url"} == {fx.WEBKIT_TRAP_ISO}


def test_an_encrypted_twin_gives_the_same_rows_as_the_plaintext_and_both_are_read(world: dict[str, Any]) -> None:
    _put_plain(world, "Bookmarks", "same")
    _put_encrypted(world, "EncryptedBookmarks2", "same")

    _, rows = _run(world, BOOKMARKS, world["decryption"])

    plain = {
        tuple(row[key] for key in ("node_id", "name", "type", "url", "root", "parent_id", "timestamp", "time_kind"))
        for row in rows
        if row["source_file"].endswith("/Bookmarks")
    }
    sealed = {
        tuple(row[key] for key in ("node_id", "name", "type", "url", "root", "parent_id", "timestamp", "time_kind"))
        for row in rows
        if row["source_file"].endswith("/EncryptedBookmarks2")
    }
    assert plain == sealed
    assert len(plain) > 1


def test_an_encrypted_file_that_differs_from_its_plaintext_shows_the_difference(world: dict[str, Any]) -> None:
    _put_plain(world, "Bookmarks", "old")
    _put_encrypted(world, "EncryptedBookmarks2", "new")

    _, rows = _run(world, BOOKMARKS, world["decryption"])

    assert _bookmark_urls(rows) == {"Bookmarks": {"https://old.test/"}, "EncryptedBookmarks2": {"https://new.test/"}}


def test_without_secrets_an_encrypted_file_gives_no_row_and_one_warning_and_the_plaintext_is_unchanged(world: dict[str, Any]) -> None:
    _put_plain(world, "Bookmarks", "plain")
    _put_encrypted(world, "EncryptedBookmarks2", "sealed")
    _put_encrypted(world, "EncryptedAccountBookmarks2", "account", prefix=b"v20", key=APP_KEY)

    context, rows = _run(world, BOOKMARKS, None)

    assert _bookmark_urls(rows) == {"Bookmarks": {"https://plain.test/"}}
    assert list(_codes(context)) == ["W_BROWSER_BOOKMARKS_ENCRYPTED"]
    assert KEY not in _codes(context)


def test_the_plaintext_rows_do_not_depend_on_the_secrets(world: dict[str, Any]) -> None:
    _put_plain(world, "Bookmarks", "plain")
    _put_encrypted(world, "EncryptedBookmarks2", "sealed")
    without_dir = world["tmp"] / "without"
    without_dir.mkdir()

    _, without = _run({**world, "tmp": without_dir}, BOOKMARKS, None)
    _, with_key = _run(world, BOOKMARKS, world["decryption"])

    def plain(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return sorted(
            (row["node_id"], row["name"], row["url"], row["time_kind"], row["timestamp"]) for row in rows if row["source_file"].endswith("/Bookmarks")
        )

    assert plain(without) == plain(with_key) != []


def test_a_profile_with_only_an_encrypted_file_has_no_bookmark_without_secrets_and_the_nodes_with_them(world: dict[str, Any]) -> None:
    _put_encrypted(world, "EncryptedBookmarks2", "only")

    closed_context, closed = _run(world, BOOKMARKS, None)
    opened_context, opened = _run(world, BOOKMARKS, world["decryption"])

    # The second run is the "run --secrets after a run without": it adds the rows the first could not read.
    assert closed == []
    assert list(_codes(closed_context)) == ["W_BROWSER_BOOKMARKS_ENCRYPTED"]
    assert _bookmark_urls(opened) == {"EncryptedBookmarks2": {"https://only.test/"}}
    assert opened_context.warnings == []


def test_secrets_that_give_no_key_leave_an_encrypted_file_without_rows_and_name_the_missing_key(world: dict[str, Any]) -> None:
    _put_plain(world, "Bookmarks", "plain")
    _put_encrypted(world, "EncryptedBookmarks2", "sealed")
    wrong = BrowserDecryption(
        world["decryption"].dpapi_dir, {"alice": UserSecret("not the password")}, {"alice": "alice"}, {"alice": ("Users/alice",)}
    )

    context, rows = _run(world, BOOKMARKS, wrong)

    assert _bookmark_urls(rows) == {"Bookmarks": {"https://plain.test/"}}
    assert "reason=no_master_key" in _codes(context)[KEY]
    assert "W_BROWSER_BOOKMARKS_ENCRYPTED" not in _codes(context)


def test_a_ciphertext_that_does_not_authenticate_and_an_unknown_prefix_are_warned_with_their_reason(world: dict[str, Any]) -> None:
    sealed = bytearray(_put_encrypted(world, "EncryptedBookmarks2", "tampered"))
    sealed[20] ^= 0x01
    (world["base"] / "Default" / "EncryptedBookmarks2").write_bytes(bytes(sealed))
    (world["base"] / "Default" / "EncryptedAccountBookmarks2").write_bytes(b"v11" + b"x" * 40)

    context, rows = _run(world, BOOKMARKS, world["decryption"])

    assert rows == []
    assert "reason=authentication" in _codes(context)[FAILED]
    assert "reason=unsupported_prefix" in _codes(context)[UNSUPPORTED]


@pytest.mark.parametrize("plain", [b"not json at all", b'["a", "list"]', b"", b"\xff\xfe\x00"])
def test_a_plaintext_that_is_not_a_json_object_is_invalid_json_and_leaks_nothing(world: dict[str, Any], plain: bytes) -> None:
    (world["base"] / "Default" / "EncryptedBookmarks2").write_bytes(_seal(b"v10", BROWSER_KEY, plain))

    context, rows = _run(world, BOOKMARKS, world["decryption"])

    assert rows == []
    assert list(_codes(context)) == ["W_BROWSER_JSON_INVALID"]
    assert all(plain.decode("latin-1") not in warning for warning in context.warnings if plain)


def test_the_decrypted_document_is_written_nowhere_but_as_rows(world: dict[str, Any]) -> None:
    _put_encrypted(world, "EncryptedBookmarks2", "private", marker=BOOKMARK_MARKER)
    out = world["tmp"] / "out"

    context, rows = _run(world, BOOKMARKS, world["decryption"])

    assert _bookmark_urls(rows) == {"EncryptedBookmarks2": {"https://private.test/"}}
    # The marker lives in the document's own top level, which no row has; so it appears in no file the run wrote, nor in a warning.
    assert not [
        path for path in world["tmp"].rglob("*") if path.is_file() and BOOKMARK_MARKER.encode() in path.read_bytes() and "artifact" not in path.parts
    ]
    assert out.exists()
    assert all(BOOKMARK_MARKER not in warning for warning in context.warnings)


# ----------------------------------------------------------------------
# BRW-053: flag 3 and the three CNG key stores (ADR-0149)
# ----------------------------------------------------------------------

KSP_STORES = {
    "local_service": ("Windows", "ServiceProfiles", "LocalService", "AppData", "Roaming", "Microsoft", "Crypto", "Keys"),
    "program_data_keys": ("ProgramData", "Microsoft", "Crypto", "Keys"),
    "system_keys": ("ProgramData", "Microsoft", "Crypto", "SystemKeys"),
}


def _put_ksp_key(world: dict[str, Any], store: str, name: str, ksp_key: bytes) -> None:
    """A CNG key file holding ``ksp_key`` in one of the three key stores of the key material."""
    directory = world["dpapi"].joinpath(*KSP_STORES[store])
    directory.mkdir(parents=True, exist_ok=True)
    blob = dpapi_blob(bcrypt_key_data_blob(ksp_key), SYSTEM_MASTER, guid=world["system_guid"], entropy=windows_dpapi.KSP_KEY_ENTROPY)
    (directory / name).write_bytes(cng_key_file(blob))


@pytest.mark.parametrize("store", list(KSP_STORES))
def test_flag_3_opens_with_a_ksp_key_from_any_of_the_three_stores(world: dict[str, Any], store: str) -> None:
    right = b"R" * 32
    _set_v20_content(world, _flag_3_content(APP_KEY, right))
    _put_ksp_key(world, store, "chromekey", right)
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"flag-three")), ("ten", HOST, _seal(b"v10", BROWSER_KEY, b"v-ten"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {name: row["decrypted_value"] for name, row in _by_name(rows).items()} == {"sid": "flag-three", "ten": "v-ten"}
    assert context.warnings == []


def test_a_key_that_only_authenticates_from_the_last_store_is_picked_among_decoys_in_the_others(world: dict[str, Any]) -> None:
    right = b"R" * 32
    _set_v20_content(world, _flag_3_content(APP_KEY, right))
    # The decoys come first in the scan and in name order; only GCM authentication can tell the right key, which is in SystemKeys.
    _put_ksp_key(world, "local_service", "a-decoy", b"1" * 32)
    _put_ksp_key(world, "program_data_keys", "a-decoy", b"2" * 32)
    _put_ksp_key(world, "system_keys", "a-decoy", b"3" * 32)
    _put_ksp_key(world, "system_keys", "z-right", right)
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"from-system-keys"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {"from-system-keys"}
    assert context.warnings == []


def test_flag_3_with_no_authenticating_ksp_key_is_no_ksp_key_and_the_v10_values_still_open(world: dict[str, Any]) -> None:
    _set_v20_content(world, _flag_3_content(APP_KEY, b"R" * 32))
    for store in KSP_STORES:
        _put_ksp_key(world, store, "unrelated", b"U" * 32)
    sealed = _seal(b"v20", APP_KEY, b"never")
    _cookies(world, [("sid", HOST, sealed), ("ten", HOST, _seal(b"v10", BROWSER_KEY, b"v-ten"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {name: row["decrypted_value"] for name, row in _by_name(rows).items()} == {"sid": None, "ten": "v-ten"}
    assert {row["encrypted_value"] for row in rows if row["name"] == "sid"} == {sealed.hex()}
    assert "reason=no_ksp_key" in _codes(context)[KEY]
    assert "no_local_state_key" not in " ".join(context.warnings)


def test_flag_3_with_no_key_file_at_all_is_no_ksp_key(world: dict[str, Any]) -> None:
    _set_v20_content(world, _flag_3_content(APP_KEY, b"R" * 32))
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"never"))], version=23)

    context, rows = _run(world, "chromium_cookies", world["decryption"])

    assert {row["decrypted_value"] for row in rows} == {None}
    assert "reason=no_ksp_key" in _codes(context)[KEY]


def test_no_local_state_key_keeps_its_meaning_for_an_envelope_that_does_not_open_and_for_flags_1_and_2(world: dict[str, Any]) -> None:
    # A flag 1 content whose tag does not authenticate: the envelope opened, but there is no KSP key to blame.
    tampered = bytearray(b"\x01" + NONCE + b"\x00" * 48)
    _set_v20_content(world, bytes(tampered))
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"never"))], version=23)

    flag_one_context, _ = _run(world, "chromium_cookies", world["decryption"])
    # A Local State whose envelope cannot be opened at all.
    (world["base"] / "Local State").write_text(json.dumps({"os_crypt": {"app_bound_encrypted_key": b64encode(b"APPB" + b"junk" * 30).decode()}}))
    envelope_context, _ = _run({**world, "tmp": world["tmp"] / "second"}, "chromium_cookies", world["decryption"])

    assert "reason=no_local_state_key" in _codes(flag_one_context)[KEY]
    assert "reason=no_local_state_key" in _codes(envelope_context)[KEY]


def test_a_given_v20_key_is_not_blamed_on_the_ksp_key(world: dict[str, Any]) -> None:
    _set_v20_content(world, _flag_3_content(APP_KEY, b"R" * 32))
    _cookies(world, [("sid", HOST, _seal(b"v20", APP_KEY, b"given"))], version=23)
    given = BrowserDecryption(
        world["decryption"].dpapi_dir,
        world["decryption"].windows_users,
        world["decryption"].user_folders,
        world["decryption"].dpapi_folders,
        chromium_browsers={"alice/AppData/Local/Google/Chrome/User Data": ChromiumKeys(None, APP_KEY)},
    )

    context, rows = _run(world, "chromium_cookies", given)

    assert {row["decrypted_value"] for row in rows} == {"given"}
    assert context.warnings == []
