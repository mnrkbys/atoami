# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``preserve_paths`` targets of the extraction profiles (BRW-053, the extraction part; docs/design/15-disk-image-extraction.md 15.4, ADR-0120).

The key material here is made-up bytes; what is checked is which files are taken and where they land.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from atoami.extract import extractor
from atoami.extract.manifest import MANIFEST_FILENAME
from atoami.extract.profile import ExtractTarget, load_profile
from tests.synthetic_image import build_disk_image, build_tar_filesystem
from tests.test_extract_trees import CASE_ID, HOST_ID, _extract, _manifest, _prepare

PROTECT = "Windows/System32/Microsoft/Protect/S-1-5-18"
KEYS = "ProgramData/Microsoft/Crypto/Keys"
USER_PROTECT = "AppData/Roaming/Microsoft/Protect"

FILES = {
    "Windows/System32/config/SYSTEM": b"system-hive",
    "Windows/System32/config/SYSTEM.LOG1": b"system-log1",
    "Windows/System32/config/SECURITY": b"security-hive",
    f"{PROTECT}/Preferred": b"preferred",
    f"{PROTECT}/aaaa-guid": b"master-a",
    f"{PROTECT}/User/bbbb-guid": b"master-b",
    f"{PROTECT}/User/deep/er/cccc-guid": b"master-c",
    f"{KEYS}/abc_key": b"ksp-key",
    f"Users/alice/{USER_PROTECT}/S-1-5-21-1/dddd-guid": b"alice-master",
    f"Users/alice/{USER_PROTECT}/S-1-5-21-1/Preferred": b"alice-preferred",
    f"Users/bob/{USER_PROTECT}/S-1-5-21-2/eeee-guid": b"bob-master",
    "Users/carol/NTUSER.DAT": b"carol-has-no-protect",
}


def _profile(tmp_path: Path, target: dict[str, Any]) -> Path:
    directory = tmp_path / "profiles"
    directory.mkdir()
    profile = {
        "schema_version": "1.0",
        "name": "preserve-test",
        "os": "windows",
        "detect": {"require_paths": ["/Windows/System32/config/SYSTEM"]},
        "targets": [{"artifact_type": "windows_dpapi_dir", **target}],
    }
    (directory / "preserve-test.yaml").write_text(yaml.safe_dump(profile), encoding="utf-8")
    return directory


def _run(tmp_path: Path, target: dict[str, Any], files: dict[str, bytes] = FILES) -> tuple[Path, dict[str, Any]]:
    cases_dir = _prepare(tmp_path, build_disk_image(build_tar_filesystem(files)))
    assert _extract(cases_dir, "--profiles-dir", str(_profile(tmp_path, target))) == 0
    extracted = cases_dir / CASE_ID / HOST_ID / "extracted" / "disk_image-001"
    manifest = json.loads((extracted / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    return extracted, manifest


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _out(extracted: Path) -> Path:
    return next(extracted.glob("p*/windows_dpapi_dir"))


def _warnings(manifest: dict[str, Any]) -> list[str]:
    # The other partitions of the synthetic disk have no filesystem; that is not what is under test.
    return [warning for volume in manifest["volumes"] for warning in volume["warnings"] if not warning.startswith("W_EXTRACT_UNSUPPORTED_FS")]


TARGET = {
    "preserve_paths": True,
    "paths": ["/Windows/System32/config/SYSTEM", "/Windows/System32/config/SECURITY"],
    "optional_paths": ["/Windows/System32/config/SYSTEM.LOG1", f"/{PROTECT}/**", f"/{KEYS}/**", "/Windows/ServiceProfiles/LocalService/Keys/**"],
    "per_user_paths": [f"/Users/{{username}}/{USER_PROTECT}/**"],
}


def test_the_default_is_to_flatten_and_the_key_is_a_boolean() -> None:
    assert ExtractTarget(artifact_type="windows_dpapi_dir", paths=["/a/b"]).preserve_paths is False
    assert ExtractTarget(artifact_type="windows_dpapi_dir", paths=["/a/b"], preserve_paths=True).preserve_paths is True
    with pytest.raises(ValidationError):
        ExtractTarget(artifact_type="windows_dpapi_dir", paths=["/a/b"], preserve_paths="yes")


def test_a_generate_target_cannot_preserve_paths() -> None:
    with pytest.raises(ValidationError, match="preserve_paths"):
        ExtractTarget(artifact_type="registry_dir", generate="x", preserve_paths=True)


def test_the_shipped_windows_profile_has_the_dpapi_target_as_the_design_has_it() -> None:
    profile = load_profile(Path("config/extract_profiles/windows-default.yaml"))

    target = next(target for target in profile.targets if target.artifact_type == "windows_dpapi_dir")
    assert target.preserve_paths is True
    assert target.paths == ["/Windows/System32/config/SYSTEM", "/Windows/System32/config/SECURITY"]
    assert target.per_user_paths == ["/Users/{username}/AppData/Roaming/Microsoft/Protect/**"]
    assert [other.artifact_type for other in profile.targets if other.preserve_paths and other is not target] == [
        "lnk_dir",
        "scheduled_tasks_dir",
        "defender_log_dir",
        "powershell_history_dir",
        "windows_search_dir",
        "activity_timeline_dir",
        "cryptnet_url_cache_dir",
        "rdp_cache_dir",
        "remote_access_dir",
        "web_log_dir",
        "file_collection",
        "outlook_dir",
        "office_macro_dir",
    ]


def test_files_are_kept_at_their_volume_relative_paths_at_every_depth(tmp_path: Path) -> None:
    extracted, manifest = _run(tmp_path, TARGET)

    assert _tree(_out(extracted)) == {
        "Windows/System32/config/SYSTEM": b"system-hive",
        "Windows/System32/config/SYSTEM.LOG1": b"system-log1",
        "Windows/System32/config/SECURITY": b"security-hive",
        f"{PROTECT}/Preferred": b"preferred",
        f"{PROTECT}/aaaa-guid": b"master-a",
        f"{PROTECT}/User/bbbb-guid": b"master-b",
        f"{PROTECT}/User/deep/er/cccc-guid": b"master-c",
        f"{KEYS}/abc_key": b"ksp-key",
        f"Users/alice/{USER_PROTECT}/S-1-5-21-1/dddd-guid": b"alice-master",
        f"Users/alice/{USER_PROTECT}/S-1-5-21-1/Preferred": b"alice-preferred",
        f"Users/bob/{USER_PROTECT}/S-1-5-21-2/eeee-guid": b"bob-master",
    }
    assert _warnings(manifest) == []


def test_the_user_map_names_the_user_and_the_kept_folder(tmp_path: Path) -> None:
    _run(tmp_path, TARGET)

    artifacts = [a for a in _manifest(tmp_path / "cases")["hosts"][0]["artifacts"] if a["type"] == "windows_dpapi_dir"]
    assert [a["metadata"]["user_map"] for a in artifacts] == [
        [{"username": "alice", "folder": "Users/alice"}, {"username": "bob", "folder": "Users/bob"}]
    ]


def test_a_pattern_with_no_match_is_silent_when_optional_and_a_warning_when_required(tmp_path: Path) -> None:
    files = {key: value for key, value in FILES.items() if "SECURITY" not in key and PROTECT not in key and KEYS not in key}

    _, manifest = _run(tmp_path, TARGET, files)

    warnings = _warnings(manifest)
    assert len(warnings) == 1
    assert warnings[0].startswith("W_EXTRACT_TARGET_MISSING")
    assert "SECURITY" in warnings[0]


def test_a_file_that_two_patterns_reach_is_taken_once(tmp_path: Path) -> None:
    target = {**TARGET, "optional_paths": [*TARGET["optional_paths"], f"/{PROTECT}/**", f"/{PROTECT}/User/**", f"/{PROTECT}/aaaa-guid"]}

    extracted, manifest = _run(tmp_path, target)

    assert len(_tree(_out(extracted))) == 11
    assert _warnings(manifest) == []


def test_a_path_the_output_cannot_hold_is_refused_and_the_rest_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = extractor._unsafe_output_path  # noqa: SLF001 -- the rule under which a name is refused

    def refuse_deep(relative_path: str) -> str | None:
        return "refused for the test" if "/deep/" in relative_path else real(relative_path)

    monkeypatch.setattr(extractor, "_unsafe_output_path", refuse_deep)

    extracted, manifest = _run(tmp_path, TARGET)

    unsafe = [warning for warning in _warnings(manifest) if warning.startswith("W_EXTRACT_UNSAFE_PATH")]
    assert len(unsafe) == 1
    assert f"{PROTECT}/User/deep/er/cccc-guid" in unsafe[0]
    assert f"{PROTECT}/User/deep/er/cccc-guid" not in _tree(_out(extracted))
    assert f"{PROTECT}/aaaa-guid" in _tree(_out(extracted))


def test_a_target_without_preserve_paths_still_flattens(tmp_path: Path) -> None:
    target = {
        "paths": [f"/{PROTECT}/aaaa-guid", "/Windows/System32/config/SYSTEM"],
        "per_user_paths": [f"/Users/{{username}}/{USER_PROTECT}/S-1-5-21-1/dddd-guid"],
    }

    extracted, _ = _run(tmp_path, target)

    assert _tree(_out(extracted)) == {"aaaa-guid": b"master-a", "SYSTEM": b"system-hive", "alice/dddd-guid": b"alice-master"}
    artifacts = [a for a in _manifest(tmp_path / "cases")["hosts"][0]["artifacts"] if a["type"] == "windows_dpapi_dir"]
    assert [a["metadata"]["user_map"] for a in artifacts] == [[{"username": "alice", "folder": "alice"}]]


def test_a_dir_placeholder_is_still_expanded_in_a_preserving_target(tmp_path: Path) -> None:
    target = {"preserve_paths": True, "paths": ["/Windows/System32/config/SYSTEM"], "optional_paths": [f"/{PROTECT}/{{dir}}/*"]}

    extracted, manifest = _run(tmp_path, target)

    assert _tree(_out(extracted)) == {"Windows/System32/config/SYSTEM": b"system-hive", f"{PROTECT}/User/bbbb-guid": b"master-b"}
    assert _warnings(manifest) == []


def test_the_user_map_follows_where_each_kind_of_per_user_file_was_put(tmp_path: Path) -> None:
    files = {
        **FILES,
        "Users/alice/token": b"alice-token",
        "Users/alice/AppData/Local/Vendor/prefs": b"alice-prefs",
        "Users/bob/AppData/Local/Vendor/prefs": b"bob-prefs",
    }
    target = {
        "preserve_paths": True,
        "paths": ["/Windows/System32/config/SYSTEM"],
        "per_user_paths": ["/Users/{username}/token"],
        "per_user_trees": ["/Users/{username}/AppData/Local/Vendor"],
    }

    extracted, _ = _run(tmp_path, target, files)

    assert _tree(_out(extracted)) == {
        "Windows/System32/config/SYSTEM": b"system-hive",
        "Users/alice/token": b"alice-token",
        "alice/AppData/Local/Vendor/prefs": b"alice-prefs",
        "bob/AppData/Local/Vendor/prefs": b"bob-prefs",
    }
    artifacts = [a for a in _manifest(tmp_path / "cases")["hosts"][0]["artifacts"] if a["type"] == "windows_dpapi_dir"]
    assert [a["metadata"]["user_map"] for a in artifacts] == [
        [
            {"username": "alice", "folder": "Users/alice"},
            {"username": "alice", "folder": "alice"},
            {"username": "bob", "folder": "bob"},
        ]
    ]


def test_per_user_patterns_with_different_roots_each_keep_their_own_folder(tmp_path: Path) -> None:
    files = {**FILES, "Profiles/dave/secret": b"dave-secret", "Users/alice/secret": b"alice-secret"}
    target = {
        "preserve_paths": True,
        "paths": ["/Windows/System32/config/SYSTEM"],
        "per_user_paths": ["/Users/{username}/secret", "/Profiles/{username}/secret"],
    }

    _run(tmp_path, target, files)

    artifacts = [a for a in _manifest(tmp_path / "cases")["hosts"][0]["artifacts"] if a["type"] == "windows_dpapi_dir"]
    assert [a["metadata"]["user_map"] for a in artifacts] == [
        [{"username": "alice", "folder": "Users/alice"}, {"username": "dave", "folder": "Profiles/dave"}]
    ]


def test_optional_per_user_paths_keep_equal_names_apart_and_are_silent_when_no_user_has_them(tmp_path: Path) -> None:
    target = {
        "preserve_paths": True,
        "per_user_paths": ["/Users/{username}/Recent/*.lnk"],
        "optional_per_user_paths": ["/Users/{username}/Desktop/**/*.lnk", "/Users/{username}/Downloads/**/*.lnk"],
    }
    files = {
        "Windows/System32/config/SYSTEM": b"system-hive",
        "Users/alice/Recent/a.lnk": b"recent",
        "Users/alice/Desktop/a.lnk": b"desktop",
        "Users/alice/Desktop/sub/a.lnk": b"nested",
    }

    extracted, manifest = _run(tmp_path, target, files)

    assert _tree(_out(extracted)) == {name: data for name, data in files.items() if name.startswith("Users/")}
    assert _warnings(manifest) == []


PERSISTENCE_FILES = [
    "ProgramData/Microsoft/Windows/Start Menu/Programs/StartUp/all.exe",
    "Users/alice/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/sub/run.vbs",
    "Windows/System32/WindowsPowerShell/v1.0/profile.ps1",
    "Program Files/PowerShell/7/Microsoft.PowerShell_profile.ps1",
    "Users/alice/Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1",
    "Users/alice/OneDrive - Contoso/ドキュメント/PowerShell/profile.ps1",
    "Users/alice/AppData/Local/Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe/LocalState/settings.json",
    "Windows/System32/GroupPolicy/Machine/Scripts/Startup/boot.cmd",
    "Windows/SYSVOL/domain/Policies/{31B2F340}/User/Scripts/Logon/logon.ps1",
    "Windows/SYSVOL/domain/scripts/netlogon.bat",
    "Program Files/Microsoft Office/root/Office16/XLSTART/app.xlam",
    "Users/alice/AppData/Roaming/Microsoft/Word/STARTUP/word.dotm",
    "Users/alice/AppData/Roaming/Microsoft/AddIns/addin.xlam",
    "Users/alice/AppData/Roaming/Microsoft/Templates/Normal.dotm",
    "Users/alice/AppData/Roaming/Microsoft/Outlook/VbaProject.OTM",
]


@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
def test_the_shipped_profile_takes_the_persistence_files_and_is_silent_without_them(tmp_path: Path, present: bool) -> None:
    """The file_collection target of the default profile (design 15.4「永続化に使われるファイル」, ADR-0296)."""
    profile = load_profile(Path("config/extract_profiles/windows-default.yaml"))
    target = next(target for target in profile.targets if target.artifact_type == "file_collection")
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Users/alice/NTUSER.DAT": b"hive"}
    files["Users/alice/Documents/notes.ps1"] = b"not a profile"
    if present:
        files.update({path: path.encode() for path in PERSISTENCE_FILES})

    extracted, manifest = _run(tmp_path, target.model_dump(exclude_defaults=True, mode="json"), files)

    taken = _tree(next(extracted.glob("p*/file_collection"), extracted / "none"))
    assert sorted(taken) == (sorted(PERSISTENCE_FILES) if present else [])
    assert _warnings(manifest) == []


def test_the_shipped_profile_takes_outlook_stores_and_keeps_equal_names_apart(tmp_path: Path) -> None:
    """The outlook_dir target of the default profile (design 10.23, MAIL-006)."""
    profile = load_profile(Path("config/extract_profiles/windows-default.yaml"))
    target = next(target for target in profile.targets if target.artifact_type == "outlook_dir")
    stores = [
        "Users/alice/AppData/Local/Microsoft/Outlook/archive.pst",
        "Users/alice/AppData/Local/Microsoft/Outlook/mail.ost",
        "Users/alice/Documents/Outlook Files/archive.pst",
    ]
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Users/alice/NTUSER.DAT": b"hive"}
    files |= {name: name.encode() for name in [*stores, "Users/alice/AppData/Local/Microsoft/Outlook/mail.xml"]}

    extracted, manifest = _run(tmp_path, target.model_dump(exclude_defaults=True, mode="json"), files)

    assert sorted(_tree(next(extracted.glob("p*/outlook_dir")))) == stores
    assert _warnings(manifest) == []


def test_the_shipped_profile_takes_both_base_templates_for_the_macro_reader(tmp_path: Path) -> None:
    """NormalEmail.dotm is read for macros but is not one of the persistence files (design 3.1.18, 10.18)."""
    profile = load_profile(Path("config/extract_profiles/windows-default.yaml"))
    target = next(target for target in profile.targets if target.artifact_type == "office_macro_dir")
    folder = "Users/alice/AppData/Roaming/Microsoft/Templates"
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Users/alice/NTUSER.DAT": b"hive"}
    files |= {f"{folder}/{name}": name.encode() for name in ("Normal.dotm", "NormalEmail.dotm", "Other.dotm")}

    extracted, manifest = _run(tmp_path, target.model_dump(exclude_defaults=True, mode="json"), files)

    assert sorted(_tree(next(extracted.glob("p*/office_macro_dir")))) == [f"{folder}/Normal.dotm", f"{folder}/NormalEmail.dotm"]
    assert _warnings(manifest) == []


def test_the_shipped_profile_takes_shortcuts_from_documents_and_onedrive_once(tmp_path: Path) -> None:
    """Redirected folders are reached whatever their display name is, and no file is reached by two patterns (ADR-0299)."""
    profile = load_profile(Path("config/extract_profiles/windows-default.yaml"))
    target = next(target for target in profile.targets if target.artifact_type == "lnk_dir")
    links = [
        "Users/alice/Desktop/a.lnk",
        "Users/alice/Documents/a.lnk",
        "Users/alice/Documents/sub/a.lnk",
        "Users/alice/OneDrive/a.lnk",
        "Users/alice/OneDrive - Contoso/デスクトップ/a.lnk",
        "Users/alice/OneDrive - Contoso/ドキュメント/sub/a.lnk",
    ]
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Users/alice/AppData/Roaming/Microsoft/Windows/Recent/r.lnk": b"recent"}
    files |= {name: name.encode() for name in links}

    extracted, manifest = _run(tmp_path, target.model_dump(exclude={"artifact_type"}, exclude_defaults=True), files)

    assert _tree(_out(extracted)) == {name: data for name, data in files.items() if name.startswith("Users/")}
    assert _warnings(manifest) == []


def test_the_shipped_profile_keeps_the_service_account_hives_apart_from_user_folders(tmp_path: Path) -> None:
    """``config/DEFAULT`` and the ``Default`` profile folder differ only in case (ADR-0300)."""
    profile = load_profile(Path("config/extract_profiles/windows-default.yaml"))
    target = next(target for target in profile.targets if target.artifact_type == "registry_dir")
    hives = {
        "Windows/System32/config/DEFAULT": b"dot-default",
        "Windows/System32/config/systemprofile/NTUSER.DAT": b"system-account",
        "Windows/ServiceProfiles/LocalService/NTUSER.DAT": b"local-service",
        "Windows/ServiceProfiles/LocalService/NTUSER.DAT.LOG1": b"local-service-log",
        "Windows/ServiceProfiles/NetworkService/AppData/Local/Microsoft/Windows/UsrClass.dat": b"network-service",
    }
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Users/Default/NTUSER.DAT": b"default-profile", **hives}

    extracted, manifest = _run(tmp_path, target.model_dump(exclude={"artifact_type"}, exclude_defaults=True), files)

    assert _tree(_out(extracted)) == {"SYSTEM": b"system-hive", "Default/NTUSER.DAT": b"default-profile", **hives}
    assert [warning for warning in _warnings(manifest) if "ServiceProfiles" in warning or "DEFAULT" in warning] == []


def test_a_preserved_pattern_wins_over_a_flattening_one_without_a_missing_warning(tmp_path: Path) -> None:
    target = {"paths": ["/Windows/System32/config/*"], "optional_preserved_paths": ["/Windows/System32/config/DEFAULT"]}
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Windows/System32/config/DEFAULT": b"dot-default"}

    extracted, manifest = _run(tmp_path, target, files)

    assert _tree(_out(extracted)) == {"SYSTEM": b"system-hive", "Windows/System32/config/DEFAULT": b"dot-default"}
    assert _warnings(manifest) == []

    only = {"paths": ["/Windows/System32/config/DEFAULT"], "optional_preserved_paths": ["/Windows/System32/config/DEFAULT"]}
    (tmp_path / "only").mkdir()
    extracted, manifest = _run(tmp_path / "only", only, files)
    assert _warnings(manifest) == []


def test_a_preserved_stream_pattern_on_a_non_ntfs_volume_is_warned_about(tmp_path: Path) -> None:
    target = {"paths": ["/Windows/System32/config/SYSTEM"], "optional_preserved_paths": ["/$Extend/$UsnJrnl:$J"]}

    _, manifest = _run(tmp_path, target, {"Windows/System32/config/SYSTEM": b"system-hive"})

    assert any("NTFS" in warning for warning in _warnings(manifest))


def test_a_per_user_file_that_a_preserved_pattern_took_is_not_reported_missing(tmp_path: Path) -> None:
    target = {"per_user_paths": ["/Users/{username}/NTUSER.DAT"], "optional_preserved_paths": ["/Users/alice/NTUSER.DAT"]}
    files = {"Windows/System32/config/SYSTEM": b"system-hive", "Users/alice/NTUSER.DAT": b"alice"}

    extracted, manifest = _run(tmp_path, target, files)

    assert _tree(_out(extracted)) == {"Users/alice/NTUSER.DAT": b"alice"}
    assert _warnings(manifest) == []
