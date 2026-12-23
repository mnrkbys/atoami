# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""What a browser task is given to decrypt with (BRW-053, the scheduler part; docs/design/07-job-scheduler.md「ブラウザ復号素材の構築」, ADR-0120).

The secrets are sentinel strings; the tests look for them in every place a run writes.
"""

from __future__ import annotations

import json
import pickle
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from atoami.config import CapabilityMappingConfig
from atoami.core.browser_decryption import (
    REASON_AMBIGUOUS_DPAPI_ARTIFACT,
    REASON_NO_DPAPI_ARTIFACT,
    BrowserDecryption,
    ChromiumKeys,
    FirefoxSecret,
    UserSecret,
    is_decrypting,
    select_dpapi_artifact,
)
from atoami.core.case import ArtifactEntry, CaseManifest, HostEntry, canonicalize_case_request
from atoami.core.secrets_file import load_secrets
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.vocabulary import ArtifactType, HostOS
from tests.fixtures.browser import synthetic as fx
from tests.test_scheduler import run_case_schedule

if TYPE_CHECKING:
    from atoami.runners.base import RunContext

PASSWORD, SHA1, PRIMARY = "SENTINEL-password-4c1e", "b2" * 20, "SENTINEL-primary-77aa"
ORIGIN = {"artifact_id": "disk-1", "partition_key": "p2"}
OTHER_ORIGIN = {"artifact_id": "disk-1", "partition_key": "p3"}


def _entry(artifact_id: str, kind: ArtifactType, **metadata: Any) -> ArtifactEntry:  # noqa: ANN401 -- metadata is free-form
    return ArtifactEntry(
        artifact_id=artifact_id, type=kind, path=Path(artifact_id), sha256="0" * 64, registered_at=datetime(2026, 1, 1, tzinfo=UTC), metadata=metadata
    )


def _host(*artifacts: ArtifactEntry) -> HostEntry:
    return HostEntry(host_id="host-1", os=HostOS.WINDOWS, artifacts=list(artifacts))


def test_a_derived_browser_uses_the_set_extracted_from_its_own_volume() -> None:
    browser = _entry("b", ArtifactType.BROWSER_DIR, derived_from=ORIGIN)
    mine, other = (
        _entry("k2", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=ORIGIN),
        _entry("k3", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=OTHER_ORIGIN),
    )

    assert select_dpapi_artifact(_host(browser, other, mine), browser) == (mine, None)


def test_a_derived_browser_does_not_borrow_a_set_from_another_volume() -> None:
    browser = _entry("b", ArtifactType.BROWSER_DIR, derived_from=ORIGIN)
    other = _entry("k3", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=OTHER_ORIGIN)
    handmade = _entry("k0", ArtifactType.WINDOWS_DPAPI_DIR)

    assert select_dpapi_artifact(_host(browser, other), browser) == (None, REASON_NO_DPAPI_ARTIFACT)
    assert select_dpapi_artifact(_host(browser, other, handmade), browser) == (None, REASON_NO_DPAPI_ARTIFACT)


def test_a_browser_registered_by_hand_uses_the_only_set_of_its_host() -> None:
    browser = _entry("b", ArtifactType.BROWSER_DIR)
    only = _entry("k", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=ORIGIN)

    assert select_dpapi_artifact(_host(browser, only), browser) == (only, None)
    assert select_dpapi_artifact(_host(browser), browser) == (None, REASON_NO_DPAPI_ARTIFACT)


def test_several_sets_that_cannot_be_told_apart_are_not_guessed_between() -> None:
    browser = _entry("b", ArtifactType.BROWSER_DIR)
    first, second = _entry("k1", ArtifactType.WINDOWS_DPAPI_DIR), _entry("k2", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=ORIGIN)
    twins = [_entry("k4", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=ORIGIN), _entry("k5", ArtifactType.WINDOWS_DPAPI_DIR, derived_from=ORIGIN)]
    derived = _entry("bd", ArtifactType.BROWSER_DIR, derived_from=ORIGIN)

    assert select_dpapi_artifact(_host(browser, first, second), browser) == (None, REASON_AMBIGUOUS_DPAPI_ARTIFACT)
    assert select_dpapi_artifact(_host(derived, *twins), derived) == (None, REASON_AMBIGUOUS_DPAPI_ARTIFACT)


def test_the_decrypting_capabilities_are_the_ones_the_design_names() -> None:
    assert all(
        is_decrypting(name)
        for name in (
            "chromium_cookies",
            "chromium_logins",
            "firefox_logins",
            "chromium_credit_cards",
            "chromium_bookmarks",
            "chromium_session_commands",
            "chromium_session_navigations",
            "chromium_session_frames",
            "chromium_session_form_controls",
        )
    )
    assert not any(is_decrypting(name) for name in ("chromium_visits", "firefox_cookies", "chromium_cache"))


def test_the_inputs_pickle_for_the_worker_and_do_not_print() -> None:
    inputs = BrowserDecryption(Path("k"), {"alice": UserSecret(PASSWORD)}, firefox_profiles={"alice/profile": FirefoxSecret(PRIMARY)})

    assert pickle.loads(pickle.dumps(inputs)) == inputs  # noqa: S301 -- our own object, as the worker IPC does
    assert PASSWORD not in repr(inputs)
    assert PRIMARY not in repr(inputs)


# ----------------------------------------------------------------------
# A run
# ----------------------------------------------------------------------

CASE_ID = "IR-DECRYPT"


def _mapping(*extra: str, child: tuple[str, ...] = ()) -> CapabilityMappingConfig:
    """The cookies and visits capabilities and, named in ``extra``, other pattern A browser capabilities and, in ``child``, pattern B ones."""
    runner = "atoami.runners.browser.browser."
    return CapabilityMappingConfig.model_validate(
        {
            "capabilities": {
                **{
                    name: {"artifact_types": ["browser_dir"], "runners": [{"class": f"{runner}BrowserRunner", "os": ["windows"], "enabled": True}]}
                    for name in extra
                },
                **{
                    name: {
                        "artifact_types": ["browser_dir"],
                        "runners": [{"class": f"{runner}BrowserChildTableRunner", "os": ["windows"], "enabled": True}],
                    }
                    for name in child
                },
                "chromium_cookies": {
                    "artifact_types": ["browser_dir"],
                    "runners": [{"class": f"{runner}BrowserChildTableRunner", "os": ["windows"], "enabled": True}],
                },
                "chromium_visits": {
                    "artifact_types": ["browser_dir"],
                    "runners": [{"class": f"{runner}BrowserRunner", "os": ["windows"], "enabled": True}],
                },
            }
        }
    )


def _case(
    tmp_path: Path,
    *,
    key_sets: int = 1,
    firefox_profile: bool = False,
    browser_metadata: dict[str, Any] | None = None,
    dpapi_metadata: dict[str, Any] | None = None,
) -> tuple[Path, CaseManifest, Path]:
    case_dir = tmp_path / "cases" / CASE_ID
    case_dir.mkdir(parents=True)
    browser = tmp_path / "browser"
    fx.chromium_tree(browser, user="alice")
    (browser / "bob").mkdir()
    if firefox_profile:
        (browser / "alice" / "AppData" / "Roaming" / "Mozilla" / "Firefox" / "Profiles" / "x").mkdir(parents=True)
    artifacts: list[dict[str, Any]] = [{"artifact_id": "browser-1", "type": "browser_dir", "path": str(browser), "metadata": browser_metadata or {}}]
    for number in range(key_sets):
        keys = tmp_path / f"keys{number}"
        (keys / "Windows").mkdir(parents=True)
        (keys / "Windows" / "marker").write_text(f"set {number}", encoding="utf-8")
        artifacts.append({"artifact_id": f"keys-{number}", "type": "windows_dpapi_dir", "path": str(keys), "metadata": dpapi_metadata or {}})
    manifest = canonicalize_case_request(
        {"schema_version": "1.0", "case_id": CASE_ID, "name": CASE_ID, "hosts": [{"host_id": "host-1", "os": "windows", "artifacts": artifacts}]},
        creation_operation_id="op-create",
    )
    return case_dir, manifest, browser


def _secrets(tmp_path: Path) -> Path:
    document = {
        "version": 1,
        "hosts": {
            "host-1": {
                "windows_users": {"alice": {"password": PASSWORD}, "bob": {"password_sha1": SHA1}, "carol": {"password": "SENTINEL-carol"}},
                "firefox_profiles": {"alice/AppData/Roaming/Mozilla/Firefox/Profiles/x": {"primary_password": PRIMARY}},
            }
        },
    }
    path = tmp_path / "outside" / "secrets.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, BrowserDecryption | None]]:
    """The capability and the decryption inputs of every browser task that ran."""
    seen: list[tuple[str, BrowserDecryption | None]] = []
    for runner in (BrowserRunner, BrowserChildTableRunner):
        real = runner.run

        def spy(self: Any, *, context: RunContext, tool_path: Path, artifact_path: Path, _real: Any = real) -> Path:  # noqa: ANN401
            seen.append((context.capability, context.browser_decryption))
            return _real(self, context=context, tool_path=tool_path, artifact_path=artifact_path)

        monkeypatch.setattr(runner, "run", spy)
    return seen


def _run(case_dir: Path, manifest: CaseManifest, **kwargs: object) -> None:
    run_case_schedule(
        case_id=CASE_ID,
        case_dir=case_dir,
        case_manifest=manifest,
        tool_paths={},
        export_normalized_json=False,
        capability_mapping=_mapping(),
        **kwargs,
    )


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_without_secrets_nothing_is_given_and_a_current_result_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    seen = _spy(monkeypatch)

    _run(case_dir, manifest)
    first = list(seen)
    _run(case_dir, manifest)

    assert sorted(capability for capability, _ in first) == ["chromium_cookies", "chromium_visits"]
    assert all(inputs is None for _, inputs in first)
    assert seen == first


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_with_secrets_only_the_decrypting_capabilities_run_again_and_get_only_what_the_browser_holds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    seen = _spy(monkeypatch)
    _run(case_dir, manifest)
    seen.clear()

    _run(case_dir, manifest, secrets_path=_secrets(tmp_path))

    assert [capability for capability, _ in seen] == ["chromium_cookies"]
    inputs = seen[0][1]
    assert inputs is not None
    assert inputs.unavailable is None
    assert inputs.dpapi_dir == tmp_path / "keys0"
    assert inputs.windows_users == {"alice": UserSecret(PASSWORD), "bob": UserSecret(None, SHA1)}  # carol has no folder in this browser artifact
    assert inputs.firefox_profiles == {}  # the profile directory is not in this browser artifact


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_with_secrets_the_page_state_capabilities_run_again_with_the_inputs_and_without_them_a_current_result_is_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    frames, controls = "chromium_session_frames", "chromium_session_form_controls"
    seen = _spy(monkeypatch)

    def run(**kwargs: object) -> None:
        run_case_schedule(
            case_id=CASE_ID,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths={},
            export_normalized_json=False,
            capability_mapping=_mapping(frames, controls),
            **kwargs,
        )

    run()
    seen.clear()
    run()
    assert seen == []
    run(secrets_path=_secrets(tmp_path))

    assert sorted(str(capability) for capability, _ in seen) == ["chromium_cookies", controls, frames]
    assert all(inputs is not None for _, inputs in seen)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_with_secrets_chromium_bookmarks_runs_again_for_its_encrypted_files_and_without_them_a_current_result_is_skipped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    seen = _spy(monkeypatch)

    def run(**kwargs: object) -> None:
        run_case_schedule(
            case_id=CASE_ID,
            case_dir=case_dir,
            case_manifest=manifest,
            tool_paths={},
            export_normalized_json=False,
            capability_mapping=_mapping(child=("chromium_bookmarks",)),
            **kwargs,
        )

    # A run without secrets, which could not open an encrypted file, is current until a run with secrets comes.
    run()
    seen.clear()
    run()
    assert seen == []
    run(secrets_path=_secrets(tmp_path))

    assert sorted(str(capability) for capability, _ in seen) == ["chromium_bookmarks", "chromium_cookies"]
    assert all(inputs is not None for _, inputs in seen)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_firefox_profile_the_browser_holds_gets_its_primary_password(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, manifest, _ = _case(tmp_path, firefox_profile=True)
    seen = _spy(monkeypatch)

    _run(case_dir, manifest, secrets_path=_secrets(tmp_path))

    inputs = next(inputs for capability, inputs in seen if capability == "chromium_cookies")
    assert inputs is not None
    assert inputs.firefox_profiles == {"alice/AppData/Roaming/Mozilla/Firefox/Profiles/x": FirefoxSecret(PRIMARY)}


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_browser_with_no_usable_set_is_told_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _spy(monkeypatch)
    for key_sets, reason in ((0, REASON_NO_DPAPI_ARTIFACT), (2, REASON_AMBIGUOUS_DPAPI_ARTIFACT)):
        sub = tmp_path / str(key_sets)
        sub.mkdir()
        case_dir, manifest, _ = _case(sub, key_sets=key_sets)
        seen.clear()

        _run(case_dir, manifest, secrets_path=_secrets(sub))

        cookies = next(inputs for capability, inputs in seen if capability == "chromium_cookies")
        assert cookies is not None
        assert (cookies.dpapi_dir, cookies.unavailable) == (None, reason)


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_given_keys_reach_a_browser_that_has_no_key_material_set_and_only_for_what_it_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    guid, other_guid = "0a1b2c3d-1111-2222-3333-444455556666", "ffffffff-1111-2222-3333-444455556666"
    case_dir, manifest, _ = _case(tmp_path, key_sets=0, firefox_profile=True)
    root = "alice/AppData/Local/Google/Chrome/User Data"
    document = {
        "version": 1,
        "hosts": {
            "host-1": {
                "windows_users": {
                    "alice": {"dpapi_master_keys": {"{" + guid.upper() + "}": "c3" * 64}},
                    "carol": {"dpapi_master_keys": {other_guid: "d4" * 20}},
                },
                "windows_system": {"dpapi_master_keys": {other_guid: "e5" * 64}},
                "chromium_browsers": {root: {"v10_key": "f6" * 32}, "carol/AppData/Local/Chrome": {"v20_key": "f6" * 32}},
                "firefox_profiles": {"alice/AppData/Roaming/Mozilla/Firefox/Profiles/x": {"nss_key": "a7" * 24}},
            }
        },
    }
    path = tmp_path / "outside" / "keys.json"
    path.parent.mkdir()
    path.write_text(json.dumps(document), encoding="utf-8")
    seen = _spy(monkeypatch)

    _run(case_dir, manifest, secrets_path=path)

    inputs = next(inputs for capability, inputs in seen if capability == "chromium_cookies")
    assert inputs is not None
    assert (inputs.dpapi_dir, inputs.unavailable) == (None, REASON_NO_DPAPI_ARTIFACT)
    # Only alice has a folder in this browser artifact; her master key is bytes under the normalised GUID.
    assert inputs.windows_users == {"alice": UserSecret(None, None, None, {guid: bytes.fromhex("c3" * 64)})}
    assert inputs.system_master_keys == {other_guid: bytes.fromhex("e5" * 64)}
    assert inputs.chromium_browsers == {root: ChromiumKeys(bytes.fromhex("f6" * 32), None)}
    assert inputs.firefox_profiles == {"alice/AppData/Roaming/Mozilla/Firefox/Profiles/x": FirefoxSecret(None, bytes.fromhex("a7" * 24))}


def test_a_key_material_directory_that_changed_is_refused_before_any_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    seen = _spy(monkeypatch)
    (tmp_path / "keys0" / "Windows" / "marker").write_text("changed", encoding="utf-8")

    with pytest.raises(ValueError, match="^E_INPUT_HASH_MISMATCH"):
        _run(case_dir, manifest, secrets_path=_secrets(tmp_path))

    assert seen == []


def test_a_secrets_file_that_does_not_fit_stops_the_run_before_any_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    seen = _spy(monkeypatch)
    path = tmp_path / "outside" / "bad.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"version": 1, "hosts": {"other-host": {}}}), encoding="utf-8")

    with pytest.raises(ValueError, match="^E_SECRETS_FILE_INVALID"):
        _run(case_dir, manifest, secrets_path=path)

    assert seen == []


def test_no_secret_reaches_the_case_the_status_the_logs_or_the_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, manifest, _ = _case(tmp_path)
    _spy(monkeypatch)
    secrets_path = _secrets(tmp_path)
    secrets = load_secrets(secrets_path)

    _run(case_dir, manifest, secrets_path=secrets_path)

    secret_values = [PASSWORD.encode(), SHA1.encode(), PRIMARY.encode(), b"SENTINEL-carol", PASSWORD.encode("utf-16-le")]
    leaks = [
        path.relative_to(case_dir).as_posix()
        for path in case_dir.rglob("*")
        if path.is_file() and any(value in path.read_bytes() for value in secret_values)
    ]
    assert leaks == []
    assert secrets.hosts["host-1"].windows_users["alice"].password == PASSWORD


def test_no_given_key_reaches_the_case_the_status_the_logs_or_the_meta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case_dir, manifest, _ = _case(tmp_path, firefox_profile=True)
    _spy(monkeypatch)
    guid = "0a1b2c3d-1111-2222-3333-444455556666"
    keys = {"master": "c3" * 64, "system": "e5" * 64, "v10": "f6" * 32, "v20": "b8" * 32, "nss": "a7" * 24}
    document = {
        "version": 1,
        "hosts": {
            "host-1": {
                "windows_users": {"alice": {"dpapi_master_keys": {guid: keys["master"]}}},
                "windows_system": {"dpapi_master_keys": {guid: keys["system"]}},
                "chromium_browsers": {"alice/AppData/Local/Google/Chrome/User Data": {"v10_key": keys["v10"], "v20_key": keys["v20"]}},
                "firefox_profiles": {"alice/AppData/Roaming/Mozilla/Firefox/Profiles/x": {"nss_key": keys["nss"]}},
            }
        },
    }
    path = tmp_path / "outside" / "keys.json"
    path.parent.mkdir()
    path.write_text(json.dumps(document), encoding="utf-8")

    _run(case_dir, manifest, secrets_path=path)

    secret_values = [value for key in keys.values() for value in (key.encode(), bytes.fromhex(key))]
    leaks = [
        path.relative_to(case_dir).as_posix()
        for path in case_dir.rglob("*")
        if path.is_file() and any(value in path.read_bytes() for value in secret_values)
    ]
    assert leaks == []


def _inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: dict[str, Any], **case: Any) -> BrowserDecryption:  # noqa: ANN401 -- case options
    case_dir, manifest, _ = _case(tmp_path, **case)
    seen = _spy(monkeypatch)
    path = tmp_path / "outside" / "own.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"version": 1, "hosts": {"host-1": document}}), encoding="utf-8")

    _run(case_dir, manifest, secrets_path=path)

    inputs = next(inputs for capability, inputs in seen if capability == "chromium_cookies")
    assert inputs is not None
    return inputs


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_key_that_leaves_the_artifact_selects_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "other"
    outside.mkdir()
    (tmp_path / "browser").mkdir()
    document = {
        "windows_users": {"../other": {"password": "SENTINEL-1"}, str(outside): {"password": "SENTINEL-2"}, "a\\b": {"password": "SENTINEL-3"}},
        "firefox_profiles": {"../other": {"primary_password": "SENTINEL-4"}, str(outside): {"primary_password": "SENTINEL-5"}},
    }

    inputs = _inputs(tmp_path, monkeypatch, document)

    assert (inputs.windows_users, inputs.firefox_profiles, inputs.user_folders) == ({}, {}, {})


def test_a_link_out_of_the_artifact_is_not_a_folder_the_artifact_holds(tmp_path: Path) -> None:
    from atoami.core.browser_decryption import _holds  # noqa: PLC0415, PLC2701 -- the containment rule under test

    root, outside = tmp_path / "root", tmp_path / "elsewhere"
    (root / "real").mkdir(parents=True)
    outside.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)

    assert _holds(root, "real")
    assert not _holds(root, "linked")
    assert not _holds(root, "../elsewhere")
    assert not _holds(root, str(outside))
    assert not _holds(root, "")


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_user_map_decides_which_folder_is_whose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    metadata = {"user_map": [{"username": "alice", "folder": "alice"}, {"username": "bob", "folder": "alice"}, {"username": "dave", "folder": "bob"}]}
    document = {"windows_users": {"alice": {"password": PASSWORD}, "bob": {"password": "SENTINEL-bob"}, "dave": {"password": "SENTINEL-dave"}}}

    inputs = _inputs(tmp_path, monkeypatch, document, browser_metadata=metadata)

    # Folder "alice" was registered for two users, so neither is given it; folder "bob" belongs to dave, so bob (who has no
    # folder of their own) does not get it by name.
    assert inputs.user_folders == {"bob": "dave"}
    assert inputs.windows_users == {"dave": UserSecret("SENTINEL-dave")}


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_a_collected_folder_that_is_not_the_username_is_joined_by_user_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "browser").mkdir()
    browser_metadata = {"user_map": [{"username": "alice", "folder": "bob"}]}
    dpapi_metadata = {"user_map": [{"username": "alice", "folder": "Users/Alice.DOMAIN"}]}
    document = {"windows_users": {"alice": {"password": PASSWORD}}}

    inputs = _inputs(tmp_path, monkeypatch, document, browser_metadata=browser_metadata, dpapi_metadata=dpapi_metadata)

    assert inputs.windows_users == {"alice": UserSecret(PASSWORD)}
    assert inputs.user_folders == {"bob": "alice"}
    assert inputs.dpapi_folders == {"alice": ("Users/Alice.DOMAIN",)}


@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_without_a_user_map_the_folder_is_the_username_and_the_protect_folder_is_users_username(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _inputs(tmp_path, monkeypatch, {"windows_users": {"alice": {"password": PASSWORD}}})

    assert (inputs.user_folders, inputs.dpapi_folders) == ({"alice": "alice"}, {"alice": ("Users/alice",)})


def test_an_intentional_rerun_does_not_report_a_lost_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3  # noqa: PLC0415

    case_dir, manifest, _ = _case(tmp_path)
    _spy(monkeypatch)
    _run(case_dir, manifest)

    _run(case_dir, manifest, secrets_path=_secrets(tmp_path))

    with sqlite3.connect(case_dir / "operations_log.sqlite") as conn:
        rejected = [
            row[0]
            for row in conn.execute("SELECT message FROM operation_entries WHERE event_type = 'scheduler_reconcile' AND result_status = 'rejected'")
        ]
    assert rejected == []


@pytest.mark.parametrize(
    ("user_map", "expected"),
    [
        ([{"username": "bob", "folder": "Users/alice"}], {"alice": (), "bob": ("Users/alice",)}),
        ([{"username": "alice", "folder": "Users/alice"}, {"username": "bob", "folder": "Users/alice"}], {"alice": (), "bob": ("Users/bob",)}),
        (
            [{"username": "alice", "folder": "Users/a1"}, {"username": "alice", "folder": "Users/a2"}],
            {"alice": ("Users/a1", "Users/a2"), "bob": ("Users/bob",)},
        ),
        ([{"username": "alice", "folder": "Users/a1"}, {"username": "alice", "folder": "Users/a1"}], {"alice": ("Users/a1",), "bob": ("Users/bob",)}),
        (
            [{"username": "alice", "folder": "../escape"}, {"username": "alice", "folder": "/abs"}],
            {"alice": (), "bob": ("Users/bob",)},
        ),
        ([], {"alice": ("Users/alice",), "bob": ("Users/bob",)}),
    ],
    ids=["claimed-by-another", "claimed-by-two", "several-for-one-user", "duplicate-owner", "unsafe-folders", "no-map"],
)
@pytest.mark.usefixtures("task_workers_run_in_this_process")
def test_the_protect_folders_of_a_user_follow_the_support_sets_own_user_map(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    user_map: list[dict[str, str]],
    expected: dict[str, tuple[str, ...]],
) -> None:
    document = {"windows_users": {"alice": {"password": PASSWORD}, "bob": {"password": "SENTINEL-bob"}}}

    inputs = _inputs(tmp_path, monkeypatch, document, dpapi_metadata={"user_map": user_map})

    assert inputs.dpapi_folders == expected
