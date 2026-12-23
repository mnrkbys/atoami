# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The browser decryption secrets file (BRW-053, the file part; docs/design/11-entrypoints.md「ブラウザ復号の秘密ファイル」, ADR-0120).

Every secret here is a sentinel string; what is asserted most of all is that no message made by a failure holds one.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from atoami.core.case import CaseManifest, HostEntry
from atoami.core.scheduler import _validate_run_inputs  # noqa: PLC2701 -- the check the run makes before anything starts
from atoami.core.secrets_file import SecretsFileError, load_secrets
from atoami.vocabulary import HostOS

if TYPE_CHECKING:
    from pathlib import Path

PASSWORD, SHA1, NT_HASH, PRIMARY = "SENTINEL-password-7f3a", "a1" * 20, "b2" * 16, "SENTINEL-primary-91c2"
GUID, MASTER, BROWSER, NSS = "0a1b2c3d-1111-2222-3333-444455556666", "c3" * 64, "d4" * 32, "e5" * 24
PROFILE = "alice/AppData/Roaming/Mozilla/Firefox/Profiles/abcd.default-release"


def _document(**changes: Any) -> dict[str, Any]:  # noqa: ANN401 -- a JSON document
    document = {
        "version": 1,
        "hosts": {
            "WS01": {
                "windows_users": {"alice": {"password": PASSWORD}, "bob": {"password_sha1": SHA1}, "carol": {"password_nt_hash": NT_HASH}},
                "firefox_profiles": {PROFILE: {"primary_password": PRIMARY}},
            }
        },
    }
    return {**document, **changes}


def _write(tmp_path: Path, document: object) -> Path:
    path = tmp_path / "secrets.json"
    path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    return path


def test_a_file_of_version_1_is_read(tmp_path: Path) -> None:
    secrets = load_secrets(_write(tmp_path, _document()), host_ids=["WS01", "WS02"])

    host = secrets.hosts["WS01"]
    assert host.windows_users["alice"].password == PASSWORD
    assert host.windows_users["bob"].password_sha1 == SHA1
    assert host.windows_users["carol"].password_nt_hash == NT_HASH
    assert host.firefox_profiles[PROFILE].primary_password == PRIMARY


def test_an_empty_primary_password_and_a_host_with_nothing_are_valid(tmp_path: Path) -> None:
    document = _document(hosts={"WS01": {"firefox_profiles": {PROFILE: {"primary_password": ""}}}, "WS02": {}})

    secrets = load_secrets(_write(tmp_path, document))

    assert secrets.hosts["WS01"].firefox_profiles[PROFILE].primary_password == ""
    assert secrets.hosts["WS02"].windows_users == {}


def _user(**fields: object) -> dict[str, Any]:
    return _document(hosts={"WS01": {"windows_users": {"alice": fields}}})


def _host(**fields: object) -> dict[str, Any]:
    return _document(hosts={"WS01": fields})


ROOT = "alice/AppData/Local/Google/Chrome/User Data"


@pytest.mark.parametrize(
    ("document", "pointer"),
    [
        (_document(version=2), "/version"),
        (_document(version=True), "/version"),
        (_document(version="1"), "/version"),
        ({"hosts": {}}, "/version"),
        ({"version": 1}, "/hosts"),
        ({**_document(), "extra": PASSWORD}, "/extra"),
        (_document(hosts={"WS01": {"extra": PASSWORD}}), "/hosts/WS01/extra"),
        (_user(password=PASSWORD, password_sha1=SHA1), "/hosts/WS01/windows_users/alice"),
        (_user(password=PASSWORD, password_nt_hash=NT_HASH), "/hosts/WS01/windows_users/alice"),
        (_user(password_sha1=SHA1, password_nt_hash=NT_HASH), "/hosts/WS01/windows_users/alice"),
        (_user(password=PASSWORD, password_sha1=SHA1, password_nt_hash=NT_HASH), "/hosts/WS01/windows_users/alice"),
        (_user(password_nt_hash="Z" * 32), "/hosts/WS01/windows_users/alice/password_nt_hash"),
        (_user(password_nt_hash=NT_HASH[:-1]), "/hosts/WS01/windows_users/alice/password_nt_hash"),
        (_user(password_nt_hash=NT_HASH + "a"), "/hosts/WS01/windows_users/alice/password_nt_hash"),
        (_user(password_nt_hash="x" + NT_HASH), "/hosts/WS01/windows_users/alice/password_nt_hash"),
        (_user(password_nt_hash=NT_HASH + "\n"), "/hosts/WS01/windows_users/alice/password_nt_hash"),
        (_user(password_nt_hash=SHA1), "/hosts/WS01/windows_users/alice/password_nt_hash"),
        (_user(password_sha1=NT_HASH), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(), "/hosts/WS01/windows_users/alice"),
        (_user(password=7), "/hosts/WS01/windows_users/alice/password"),
        (_user(password_sha1="Z" * 40), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(password_sha1=SHA1[:-1]), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(password_sha1="x" + SHA1), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(password_sha1=SHA1 + "z"), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(password_sha1=SHA1 + "a"), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(password_sha1=SHA1 + "\n"), "/hosts/WS01/windows_users/alice/password_sha1"),
        (_user(password=PASSWORD, master_key="00" * 64), "/hosts/WS01/windows_users/alice/master_key"),
        (
            _document(hosts={"WS01": {"firefox_profiles": {PROFILE: {}}}}),
            f"/hosts/WS01/firefox_profiles/{PROFILE.replace('/', '~1')}",
        ),
        (
            _document(hosts={"WS01": {"firefox_profiles": {PROFILE: {"primary_password": None}}}}),
            f"/hosts/WS01/firefox_profiles/{PROFILE.replace('/', '~1')}",
        ),
        (
            _document(hosts={"WS01": {"firefox_profiles": {PROFILE: {"primary_password": PRIMARY, "x": PRIMARY}}}}),
            f"/hosts/WS01/firefox_profiles/{PROFILE.replace('/', '~1')}/x",
        ),
        ([PASSWORD], "/"),
        # The raw keys (ADR-0128): a GUID that is not one, the same GUID twice once normalised, a key of another length, a key that is not hex.
        (_user(dpapi_master_keys={"not-a-guid": MASTER}), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_user(dpapi_master_keys={GUID: MASTER, "{" + GUID.upper() + "}": SHA1}), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_user(dpapi_master_keys={GUID: MASTER[:-2]}), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_user(dpapi_master_keys={"{" + GUID: MASTER}), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_user(dpapi_master_keys={GUID + "}": MASTER}), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_host(windows_system={"dpapi_master_keys": {"{" + GUID: MASTER}}), "/hosts/WS01/windows_system/dpapi_master_keys"),
        (_host(windows_system={"dpapi_master_keys": {GUID + "}": MASTER}}), "/hosts/WS01/windows_system/dpapi_master_keys"),
        (_user(dpapi_master_keys={GUID: "z" * 128}), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_user(dpapi_master_keys={GUID: MASTER}, password=PASSWORD, password_sha1=SHA1), "/hosts/WS01/windows_users/alice"),
        (_user(dpapi_master_keys={}), "/hosts/WS01/windows_users/alice"),
        (_user(dpapi_master_keys=[MASTER]), "/hosts/WS01/windows_users/alice/dpapi_master_keys"),
        (_host(windows_system={"dpapi_master_keys": {"x": MASTER}}), "/hosts/WS01/windows_system/dpapi_master_keys"),
        (_host(windows_system={}), "/hosts/WS01/windows_system/dpapi_master_keys"),
        (_host(chromium_browsers={ROOT: {}}), "/hosts/WS01/chromium_browsers/alice~1AppData~1Local~1Google~1Chrome~1User Data"),
        (
            _host(chromium_browsers={ROOT: {"v10_key": BROWSER[:-2]}}),
            "/hosts/WS01/chromium_browsers/alice~1AppData~1Local~1Google~1Chrome~1User Data/v10_key",
        ),
        (
            _host(chromium_browsers={ROOT: {"v20_key": "g" * 64}}),
            "/hosts/WS01/chromium_browsers/alice~1AppData~1Local~1Google~1Chrome~1User Data/v20_key",
        ),
        (
            _host(chromium_browsers={ROOT: {"v10_key": BROWSER, "x": BROWSER}}),
            "/hosts/WS01/chromium_browsers/alice~1AppData~1Local~1Google~1Chrome~1User Data/x",
        ),
        (
            _host(firefox_profiles={PROFILE: {"primary_password": PRIMARY, "nss_key": NSS}}),
            f"/hosts/WS01/firefox_profiles/{PROFILE.replace('/', '~1')}",
        ),
        (_host(firefox_profiles={PROFILE: {"nss_key": NSS[:-2]}}), f"/hosts/WS01/firefox_profiles/{PROFILE.replace('/', '~1')}/nss_key"),
        (_host(firefox_profiles={PROFILE: {"nss_key": "z" * 48}}), f"/hosts/WS01/firefox_profiles/{PROFILE.replace('/', '~1')}/nss_key"),
    ],
)
def test_an_invalid_file_names_the_field_and_no_value(tmp_path: Path, document: object, pointer: str) -> None:
    path = _write(tmp_path, document)

    with pytest.raises(SecretsFileError) as caught:
        load_secrets(path)

    message = str(caught.value)
    assert message.startswith("E_SECRETS_FILE_INVALID")
    assert message.endswith(f" at {pointer}")
    assert message.count(str(path)) == 1
    assert not any(secret in message for secret in (PASSWORD, SHA1, NT_HASH, PRIMARY, MASTER, BROWSER, NSS))


@pytest.mark.parametrize("content", ["{not json", "", "﻿", PASSWORD])
def test_text_that_is_not_json_is_invalid_and_does_not_echo_itself(tmp_path: Path, content: str) -> None:
    path = _write(tmp_path, content)

    with pytest.raises(SecretsFileError) as caught:
        load_secrets(path)

    assert str(caught.value).startswith("E_SECRETS_FILE_INVALID")
    assert PASSWORD not in str(caught.value)


def test_bytes_that_are_not_utf8_are_invalid(tmp_path: Path) -> None:
    path = tmp_path / "secrets.json"
    path.write_bytes(b'{"version": 1, "hosts": {"\xff": {}}}')

    with pytest.raises(SecretsFileError, match="^E_SECRETS_FILE_INVALID"):
        load_secrets(path)


def test_a_host_the_case_does_not_have_is_invalid_and_is_named_by_pointer_only(tmp_path: Path) -> None:
    path = _write(tmp_path, _document())

    with pytest.raises(SecretsFileError) as caught:
        load_secrets(path, host_ids=["OTHER"])

    assert str(caught.value).startswith("E_SECRETS_FILE_INVALID")
    assert str(caught.value).endswith("at /hosts/WS01")


def test_a_file_that_cannot_be_read_is_unreadable(tmp_path: Path) -> None:
    for path in (tmp_path / "absent.json", tmp_path):
        with pytest.raises(SecretsFileError, match="^E_SECRETS_FILE_UNREADABLE") as caught:
            load_secrets(path)
        assert str(path) in str(caught.value)


def test_the_models_do_not_print_their_secrets(tmp_path: Path) -> None:
    secrets = load_secrets(_write(tmp_path, _document()))

    shown = repr(secrets.hosts["WS01"].windows_users) + repr(secrets.hosts["WS01"].firefox_profiles) + repr(secrets)
    assert not any(secret in shown for secret in (PASSWORD, SHA1, PRIMARY))


def _manifest(*host_ids: str) -> CaseManifest:
    return CaseManifest(case_id="c1", name="c1", creation_operation_id="op", hosts=[HostEntry(host_id=host, os=HostOS.WINDOWS) for host in host_ids])


def _validate(path: Path | None, case_dir: Path, *host_ids: str) -> object:
    return _validate_run_inputs(tasks=[], resolved_tool_paths={}, secrets_path=path, case_manifest=_manifest(*host_ids), case_dir=case_dir)


def test_the_run_checks_the_file_before_anything_starts_and_keeps_what_it_read(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    path = _write(tmp_path, _document())

    kept = _validate(path, case_dir, "WS01")
    path.write_text("changed after the read", encoding="utf-8")

    assert kept is not None
    assert kept.hosts["WS01"].windows_users["alice"].password == PASSWORD  # type: ignore[attr-defined]
    assert _validate(None, case_dir, "WS01") is None
    path.write_text(json.dumps(_document()), encoding="utf-8")
    with pytest.raises(SecretsFileError, match="^E_SECRETS_FILE_INVALID"):
        _validate(path, case_dir, "OTHER")
    with pytest.raises(SecretsFileError, match="^E_SECRETS_FILE_UNREADABLE"):
        _validate(tmp_path / "absent.json", case_dir, "WS01")


def test_a_file_inside_the_case_is_refused_even_through_a_link(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    (case_dir / "WS01").mkdir(parents=True)
    inside = case_dir / "WS01" / "secrets.json"
    inside.write_text(json.dumps(_document()), encoding="utf-8")
    outside_link = tmp_path / "link.json"
    outside_link.symlink_to(inside)
    elsewhere = _write(tmp_path, _document())
    link_dir = tmp_path / "linkdir"
    link_dir.symlink_to(case_dir, target_is_directory=True)

    for path in (inside, outside_link, link_dir / "WS01" / "secrets.json", case_dir / "WS01" / ".." / "WS01" / "secrets.json"):
        with pytest.raises(SecretsFileError) as caught:
            _validate(path, case_dir, "WS01")
        assert str(caught.value).startswith("E_SECRETS_FILE_INVALID")
        assert PASSWORD not in str(caught.value)
    assert _validate(elsewhere, case_dir, "WS01") is not None


@pytest.mark.parametrize("command", ["run", "reanalyze"])
def test_run_and_reanalyze_take_secrets_and_nothing_else_does(command: str) -> None:
    from pathlib import Path  # noqa: PLC0415

    from atoami.cli._parser import _build_parser  # noqa: PLC0415, PLC2701

    parser = _build_parser()
    assert parser.parse_args([command, "--case-id", "c1", "--secrets", "s.json"]).secrets == Path("s.json")
    assert parser.parse_args([command, "--case-id", "c1"]).secrets is None
    with pytest.raises(SystemExit):
        parser.parse_args(["status", "--case-id", "c1", "--secrets", "s.json"])


def test_the_raw_keys_are_read_with_their_guids_normalised(tmp_path: Path) -> None:
    document = _document(
        hosts={
            "WS01": {
                "windows_users": {
                    "alice": {"password": PASSWORD, "dpapi_master_keys": {"{" + GUID.upper() + "}": MASTER}},
                    "dave": {"dpapi_master_keys": {GUID: SHA1}},
                },
                "windows_system": {"dpapi_master_keys": {GUID: MASTER}},
                "chromium_browsers": {ROOT: {"v10_key": BROWSER, "v20_key": BROWSER.upper()}, "bob/x": {"v20_key": BROWSER}},
                "firefox_profiles": {PROFILE: {"nss_key": NSS}, "b/x": {"nss_key": NSS + "e5" * 8}},
            }
        }
    )

    host = load_secrets(_write(tmp_path, document)).hosts["WS01"]

    assert host.windows_users["alice"].dpapi_master_keys == {GUID: MASTER}
    assert host.windows_users["dave"].password is None
    assert host.windows_users["dave"].dpapi_master_keys == {GUID: SHA1}
    assert host.windows_system is not None
    assert host.windows_system.dpapi_master_keys == {GUID: MASTER}
    assert (host.chromium_browsers[ROOT].v10_key, host.chromium_browsers["bob/x"].v10_key) == (BROWSER, None)
    assert host.firefox_profiles[PROFILE].nss_key == NSS
    assert host.firefox_profiles[PROFILE].primary_password is None
    assert all(
        repr(secret).endswith("(...)")
        for secret in (host.windows_users["alice"], host.windows_system, host.chromium_browsers[ROOT], host.firefox_profiles[PROFILE])
    )


@pytest.mark.parametrize(
    "text",
    [
        '{"version": 1, "version": 1, "hosts": {}}',
        '{"version": 1, "hosts": {"WS01": {}, "WS01": {}}}',
        f'{{"version": 1, "hosts": {{"WS01": {{"windows_users": {{"alice": {{"dpapi_master_keys": {{"{GUID}": "{MASTER}", "{GUID}": "{SHA1}"}}}}}}}}}}}}',
        f'{{"version": 1, "hosts": {{"WS01": {{"windows_users": {{"alice": {{"password": "{PASSWORD}", "password": "{PASSWORD}"}}}}}}}}}}',
    ],
    ids=["version", "host", "master key GUID", "password"],
)
def test_an_object_that_names_a_key_twice_is_invalid_and_the_message_holds_no_value(tmp_path: Path, text: str) -> None:
    path = tmp_path / "secrets.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(SecretsFileError) as caught:
        load_secrets(path)

    message = str(caught.value)
    assert message.startswith("E_SECRETS_FILE_INVALID")
    assert not any(secret in message for secret in (PASSWORD, SHA1, MASTER, GUID))
