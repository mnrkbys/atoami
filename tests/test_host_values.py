# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The host-common values built from a host's SOFTWARE hives (HV-001 to HV-004).

The hives are written by ``tests/synthetic_hive.py``; a real host's SOFTWARE hive holds the
operator's traces and stays out of the repository (docs/design/14 14.19節). Scheduling and the
RunContext of these values are HV-005 to HV-007, in ``tests/test_host_values_run.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import struct
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from atoami.core.host_values import GROUP_NAMES, RegistryArtifactInput, build_host_values, write_host_values
from tests.synthetic_hive import REG_BINARY, REG_DWORD, Key, build_hive, build_transaction_log

if TYPE_CHECKING:
    import pytest

REG_SZ = 1
BUILT_AT = "2026-10-19T03:00:02Z"
LAST_WRITTEN = datetime.fromtimestamp(1_700_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

GUID_EXT_BOTH = "{7d4908ba-3da5-4f6b-8545-0f8c1c4b0001}"
GUID_EXT_NAME = "{7d4908ba-3da5-4f6b-8545-0f8c1c4b0002}"
GUID_EXT_DLL = "{7d4908ba-3da5-4f6b-8545-0f8c1c4b0003}"
GUID_EXT_NONE = "{7d4908ba-3da5-4f6b-8545-0f8c1c4b0004}"
GUID_IFACE = "{0f67e3b5-4b4d-4c7e-b4c3-2c2b1e4e5001}"
GUID_IFACE2 = "{0f67e3b5-4b4d-4c7e-b4c3-2c2b1e4e5002}"
GUID_IFACE3 = "{0f67e3b5-4b4d-4c7e-b4c3-2c2b1e4e5003}"
GUID_IFACE4 = "{0f67e3b5-4b4d-4c7e-b4c3-2c2b1e4e5004}"
GUID_PROFILE = "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6001}"
GUID_PROFILE2 = "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6009}"
GUID_PROFILE3 = "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f600a}"
GUID_PROFILE4 = "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f600b}"
GUID_FOLDER = "{dff63b39-71d2-44e8-a3d2-41ff65debf01}"
GUID_FOLDER_REF = "{dff63b39-71d2-44e8-a3d2-41ff65debf02}"
GUID_FOLDER_REF_TARGET = "{dff63b39-71d2-44e8-a3d2-41ff65debf03}"
GUID_FOLDER_NOT_NAME = "{dff63b39-71d2-44e8-a3d2-41ff65debf04}"
GUID_CLSID_DEFAULT = "{20d04fe0-3aea-1069-a2d8-08002b303001}"
GUID_CLSID_REF = "{20d04fe0-3aea-1069-a2d8-08002b303002}"
GUID_CLSID_FOLDER = "{20d04fe0-3aea-1069-a2d8-08002b303003}"
GUID_CLSID_DESKTOP = "{20d04fe0-3aea-1069-a2d8-08002b303004}"
GUID_CLSID_MYCOMPUTER = "{20d04fe0-3aea-1069-a2d8-08002b303005}"
GUID_CLSID_NONE = "{20d04fe0-3aea-1069-a2d8-08002b303006}"


def text(value: str) -> tuple[int, bytes]:
    """A REG_SZ as the registry writes it, with a terminating NUL yarp does not always remove."""
    return REG_SZ, f"{value}\x00\x00".encode("utf-16-le")


def channel_hints(ssid: bytes) -> tuple[int, bytes]:
    return REG_BINARY, struct.pack("<I", len(ssid)) + ssid.ljust(32, b"\x00")


def software_root() -> Key:
    """A SOFTWARE tree with every group's parent, and the marker key docs/design/07 7章 looks for."""
    root = Key("ROOT")
    microsoft = root.add("Microsoft")
    microsoft.add("Windows NT").add("CurrentVersion")
    microsoft.add("Windows").add("CurrentVersion").add("Explorer")
    microsoft.add("WlanSvc").add("Interfaces")
    root.add("Classes").add("CLSID")
    return root


def write_software(path: Path, root: Key) -> Path:
    path.write_bytes(build_hive(root))
    return path


def child_or_add(parent: Key, name: str) -> Key:
    """The named child of a parent, added only once: a real hive holds one interface, one Extensions key, and so on."""
    return next((child for child in parent.subkeys if child.name == name), None) or parent.add(name)


def add_srum(root: Key, guid: str, *, name: str | None = None, dll_name: str | None = None) -> None:
    extensions = child_or_add(child_or_add(root.find("Microsoft\\Windows NT\\CurrentVersion"), "SRUM"), "Extensions")
    key = extensions.add(guid)
    if name is not None:
        key.values[""] = text(name)
    if dll_name is not None:
        key.values["DllName"] = text(dll_name)


def add_profile(root: Key, interface: str, profile: str, *, index: int | str | None, hints: bytes | None) -> None:
    interfaces = root.find("Microsoft\\WlanSvc\\Interfaces")
    key = child_or_add(child_or_add(child_or_add(interfaces, interface), "Profiles"), profile)
    if isinstance(index, int):
        key.values["ProfileIndex"] = (REG_DWORD, struct.pack("<I", index))
    elif isinstance(index, str):
        key.values["ProfileIndex"] = text(index)
    if hints is not None:
        key.add("MetaData").values["Channel Hints"] = (REG_BINARY, hints)


def add_folder(root: Key, guid: str, name: str | None) -> None:
    explorer = root.find("Microsoft\\Windows\\CurrentVersion\\Explorer")
    key = child_or_add(child_or_add(explorer, "FolderDescriptions"), guid)
    if name is not None:
        key.values["Name"] = text(name)


def full_software_hive() -> Key:
    """One hive with every group, and the values docs/design/10 「グループ」 rules out alongside the ones it keeps."""
    root = software_root()
    add_srum(root, GUID_EXT_BOTH, name="Microsoft:Network", dll_name="srnet.dll")
    add_srum(root, GUID_EXT_NAME, name="Microsoft:Logon")
    add_srum(root, GUID_EXT_DLL, dll_name="srwpn.dll")
    add_srum(root, GUID_EXT_NONE)

    add_profile(root, GUID_IFACE, GUID_PROFILE, index=268435457, hints=channel_hints(b"Skynet")[1])
    add_profile(root, GUID_IFACE, "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6002}", index=268435458, hints=channel_hints(b"\xff\x80")[1])
    add_profile(root, GUID_IFACE, "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6003}", index=268435459, hints=struct.pack("<I", 40) + bytes(32))
    add_profile(root, GUID_IFACE, "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6004}", index=268435460, hints=struct.pack("<I", 6) + bytes(31))
    add_profile(root, GUID_IFACE, "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6005}", index=None, hints=channel_hints(b"Skynet")[1])
    add_profile(root, GUID_IFACE, "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6006}", index=268435461, hints=None)
    add_profile(root, GUID_IFACE, "{1d50459e-9b5c-4d8f-b6c8-3d3c2f5f6007}", index="042", hints=channel_hints(b"Hotel")[1])

    add_folder(root, GUID_FOLDER, "Personal")
    add_folder(root, GUID_FOLDER_REF, "@shell32.dll,-21798")
    add_folder(root, GUID_FOLDER_REF_TARGET, "My Video")
    add_folder(root, GUID_FOLDER_NOT_NAME, GUID_FOLDER_REF_TARGET)
    add_folder(root, GUID_CLSID_DEFAULT, "Competing")

    explorer = root.find("Microsoft\\Windows\\CurrentVersion\\Explorer")
    clsid = root.find("Classes\\CLSID")
    clsid.add("Shell")  # a subkey no GUID: not a shell folder
    clsid.add(GUID_CLSID_DEFAULT).values[""] = text("This PC")
    bag = clsid.add(GUID_CLSID_REF).add("Instance").add("InitPropertyBag")
    bag.values[""] = text("@-named CLSID")
    bag.values["TargetKnownFolder"] = text(GUID_FOLDER_REF_TARGET.lower())
    clsid.add(GUID_CLSID_FOLDER).values[""] = text("CLSID_InternalName")
    add_folder(root, GUID_CLSID_FOLDER, "My Documents")
    explorer.add("Desktop").add("NameSpace").add(GUID_CLSID_DESKTOP).values[""] = text("Desktop")
    clsid.add(GUID_CLSID_DESKTOP).values[""] = text("@shell32.dll,-21771")
    explorer.add("MyComputer").add("NameSpace").add(GUID_CLSID_MYCOMPUTER).values[""] = text("This PC")
    clsid.add(GUID_CLSID_MYCOMPUTER).values[""] = text("@%SystemRoot%\\system32\\shell32.dll,-21770")
    clsid.add(GUID_CLSID_NONE).values[""] = text("CLSID_SearchFolder")
    return root


def build(artifacts: list[RegistryArtifactInput]) -> dict:
    return build_host_values("IR-2024-001", "DC01", artifacts, built_at=BUILT_AT)


def artifact(path: Path, artifact_id: str = "reg-001") -> RegistryArtifactInput:
    return RegistryArtifactInput(artifact_id, path)


def digest_of(payload: dict) -> str:
    dump = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(dump.encode("utf-8")).hexdigest()


# HV-001: which files are SOFTWARE hives, and how they are read


def test_a_software_hive_is_found_by_its_marker_key_not_its_name(tmp_path: Path) -> None:
    """HV-001: a renamed SOFTWARE is read; a SYSTEM named ``SOFTWARE`` gives no source row and no value."""
    renamed = tmp_path / "HIVE.DAT"
    renamed.write_bytes(build_hive(full_software_hive()))
    system_named = tmp_path / "SYSTEM-copy"
    system_root = Key("ROOT")
    system_root.add("ControlSet001").add("Control")
    system_named.write_bytes(build_hive(system_root))

    values = build([artifact(renamed, "reg-soft"), artifact(system_named, "reg-syst")])

    assert [(row["artifact_id"], row["source_file"], row["status"]) for row in values["sources"]] == [("reg-soft", "HIVE.DAT", "read")]
    assert values["groups"]["known_folders"]["entries"][GUID_FOLDER.lower()]["value"] == {"name": "Personal"}


def test_a_directory_applies_its_logs_and_a_lone_hive_ignores_logs_beside_it(tmp_path: Path) -> None:
    """HV-001: the directory reads the log-carried value; a `registry_hive` file beside the same logs does not."""
    directory = tmp_path / "dir"
    directory.mkdir()
    base = software_root()
    add_srum(base, GUID_EXT_BOTH, name="Old", dll_name="old.dll")
    updated = software_root()
    add_srum(updated, GUID_EXT_BOTH, name="New", dll_name="new.dll")
    (directory / "SOFTWARE").write_bytes(build_hive(base, dirty=True))
    (directory / "SOFTWARE.LOG1").write_bytes(build_transaction_log(build_hive(updated), sequence=2))
    (directory / "SOFTWARE.LOG2").write_bytes(build_transaction_log(build_hive(updated), sequence=3))

    file_input = tmp_path / "file"
    file_input.mkdir()
    (file_input / "SOFTWARE").write_bytes(build_hive(base, dirty=True))
    (file_input / "SOFTWARE.LOG1").write_bytes(b"garbage" * 100)
    (file_input / "SOFTWARE.LOG2").write_bytes(build_transaction_log(build_hive(updated), sequence=2))

    before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in directory.rglob("*")}

    from_directory = build([RegistryArtifactInput("reg-dir", directory)])
    from_file = build([RegistryArtifactInput("reg-file", file_input / "SOFTWARE")])

    assert {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in directory.rglob("*")} == before
    assert from_directory["groups"]["srum_extensions"]["entries"][GUID_EXT_BOTH]["value"] == {"name": "New", "dll_name": "new.dll"}
    assert from_directory["groups"]["srum_extensions"]["entries"][GUID_EXT_BOTH]["sources"][0]["source_file"] == "SOFTWARE"
    assert [row["status"] for row in from_directory["sources"]] == ["read"]
    assert from_file["groups"]["srum_extensions"]["entries"][GUID_EXT_BOTH]["value"] == {"name": "Old", "dll_name": "old.dll"}
    assert [row["status"] for row in from_file["sources"]] == ["read"]
    assert [row["artifact_id"] for row in from_file["sources"]] == ["reg-file"]


def test_a_derived_artifact_is_read_when_materialized_and_recorded_when_not(tmp_path: Path) -> None:
    """HV-001: the disk-image-derived hive is read like any other; a pruned one is `not_materialized`."""
    extracted = tmp_path / "extracted"
    extracted.parent.mkdir(exist_ok=True)
    write_software(extracted, full_software_hive())

    read = build([RegistryArtifactInput("reg-derived", extracted)])
    pruned = build([RegistryArtifactInput("reg-pruned", tmp_path / "gone" / "SOFTWARE", materialized=False)])

    assert read["groups"]["known_folders"]["entries"] != {}
    assert pruned["sources"] == [{"artifact_id": "reg-pruned", "source_file": None, "status": "not_materialized", "reason": None}]
    assert all(group["entries"] == {} and group["conflicts"] == {} for group in pruned["groups"].values())


def test_a_hive_that_cannot_be_opened_gives_no_value_and_a_broken_log_gives_the_hive_as_is(tmp_path: Path) -> None:
    """HV-001: `unreadable` records no source file and no value; `log_recovery_failed` reads the hive as it stands."""
    broken = tmp_path / "broken"
    broken.parent.mkdir(exist_ok=True)
    broken.write_bytes(b"regf" + bytes(4092) + b"junk")

    directory = tmp_path / "dirty"
    directory.mkdir()
    (directory / "SOFTWARE").write_bytes(build_hive(full_software_hive(), dirty=True))
    (directory / "SOFTWARE.LOG1").write_bytes(b"garbage log" * 100)
    (directory / "SOFTWARE.LOG2").write_bytes(b"garbage log" * 77)

    unopenable = build([artifact(broken)])
    recovered = build([RegistryArtifactInput("reg-dirty", directory)])

    (row,) = unopenable["sources"]
    assert (row["artifact_id"], row["source_file"], row["status"]) == ("reg-001", None, "unreadable")
    assert row["reason"]
    assert all(group["entries"] == {} for group in unopenable["groups"].values())

    (row,) = recovered["sources"]
    assert row["status"] == "log_recovery_failed"
    assert row["reason"]
    assert row["source_file"] == "SOFTWARE"
    assert recovered["groups"]["known_folders"]["entries"][GUID_FOLDER.lower()]["value"] == {"name": "Personal"}


def test_a_key_with_an_undecodable_stamp_costs_its_hive_the_values_and_not_the_host(tmp_path: Path) -> None:
    """HV-001: a last-written stamp outside datetime's range makes its hive unreadable; the next hive is still read."""
    broken = software_root()
    add_srum(broken, GUID_EXT_NAME, name="Alpha")
    broken.find(f"Microsoft\\Windows NT\\CurrentVersion\\SRUM\\Extensions\\{GUID_EXT_NAME}").last_written = 10**12

    values = build(
        [
            artifact(write_software(tmp_path / "broken", broken), "reg-a"),
            artifact(write_software(tmp_path / "healthy", full_software_hive()), "reg-b"),
        ]
    )

    (row,) = [source for source in values["sources"] if source["artifact_id"] == "reg-a"]
    assert (row["source_file"], row["status"]) == (None, "unreadable")
    assert row["reason"]
    assert values["groups"]["srum_extensions"]["entries"][GUID_EXT_NAME]["value"] == {"name": "Microsoft:Logon", "dll_name": None}


def test_a_candidate_the_file_system_will_not_open_is_recorded_as_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-001: a candidate that cannot be opened becomes an unreadable source; the healthy hive beside it is still read."""
    directory = tmp_path / "locked"
    directory.mkdir()
    write_software(directory / "SOFTWARE", full_software_hive())
    write_software(directory / "SECURITY", full_software_hive())
    real_open = Path.open

    def blocked_open(self: Path, *args: object, **kwargs: object) -> object:
        if self.name == "SECURITY":
            raise PermissionError(13, "Permission denied", str(self))  # noqa: TRY003
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", blocked_open)

    values = build([artifact(directory)])

    (row,) = [source for source in values["sources"] if source["status"] == "unreadable"]
    assert (row["artifact_id"], row["source_file"]) == ("reg-001", None)
    assert row["reason"]
    (row,) = [source for source in values["sources"] if source["status"] == "read"]
    assert row["source_file"] == "SOFTWARE"
    assert values["groups"]["srum_extensions"]["entries"]


def test_a_directory_that_cannot_be_searched_is_recorded_as_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-001: a directory the traversal cannot search becomes an unreadable source; its healthy siblings are still read."""
    directory = tmp_path / "registry"
    hidden = directory / "Users"
    hidden.mkdir(parents=True)
    write_software(directory / "SOFTWARE", full_software_hive())
    write_software(hidden / "SOFTWARE", full_software_hive())
    real_scandir = os.scandir

    def blocked_scandir(path: object, *args: object, **kwargs: object) -> object:
        if Path(path) == hidden:
            raise PermissionError(13, "Permission denied", str(hidden))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", blocked_scandir)

    values = build([artifact(directory)])

    (row,) = [source for source in values["sources"] if source["status"] == "unreadable"]
    assert (row["artifact_id"], row["source_file"]) == ("reg-001", None)
    assert "Users" in row["reason"]
    (row,) = [source for source in values["sources"] if source["status"] == "read"]
    assert row["source_file"] == "SOFTWARE"
    assert values["groups"]["srum_extensions"]["entries"]


def test_a_fifo_beside_the_hives_is_no_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """HV-001: a non-regular entry such as a named pipe is skipped, never opened; the regular hives are still read."""
    directory = tmp_path / "registry"
    directory.mkdir()
    write_software(directory / "SOFTWARE", full_software_hive())
    (directory / "collector.pipe").touch()
    real_stat = Path.stat

    def fifo_stat(self: Path, **kwargs: object) -> object:
        if self.name == "collector.pipe":
            return SimpleNamespace(st_mode=stat.S_IFIFO | 0o666)
        return real_stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", fifo_stat)

    values = build([artifact(directory)])

    assert [source for source in values["sources"] if source["status"] == "unreadable"] == []
    (row,) = [source for source in values["sources"] if source["status"] == "read"]
    assert row["source_file"] == "SOFTWARE"
    assert values["groups"]["srum_extensions"]["entries"]


def test_an_artifact_path_that_cannot_be_examined_is_recorded_as_unreadable(tmp_path: Path) -> None:
    """HV-001: an artifact whose path cannot even be stat-ed is unreadable, not silently empty."""
    values = build([artifact(tmp_path / "missing")])

    (row,) = values["sources"]
    assert (row["artifact_id"], row["source_file"], row["status"]) == ("reg-001", None, "unreadable")
    assert row["reason"]


# HV-002: the groups' keys, values and sources


def test_the_srum_group_takes_the_default_value_and_dll_name(tmp_path: Path) -> None:
    """HV-002: keys with only one of the two values keep the other null; a key with neither is no entry."""
    values = build([artifact(write_software(tmp_path / "SOFTWARE", full_software_hive()))])
    entries = values["groups"]["srum_extensions"]["entries"]

    assert entries[GUID_EXT_BOTH]["value"] == {"name": "Microsoft:Network", "dll_name": "srnet.dll"}
    assert entries[GUID_EXT_NAME]["value"] == {"name": "Microsoft:Logon", "dll_name": None}
    assert entries[GUID_EXT_DLL]["value"] == {"name": None, "dll_name": "srwpn.dll"}
    assert GUID_EXT_NONE.lower() not in entries
    source = entries[GUID_EXT_BOTH]["sources"][0]
    assert source == {
        "artifact_id": "reg-001",
        "source_file": "SOFTWARE",
        "key_path": f"Microsoft\\Windows NT\\CurrentVersion\\SRUM\\Extensions\\{GUID_EXT_BOTH}",
        "value_name": "",
        "last_written": LAST_WRITTEN,
    }


def test_the_wlan_group_keys_profiles_by_profile_index_and_decodes_the_ssid(tmp_path: Path) -> None:
    """HV-002: UTF-8 and hex SSIDs; malformed profiles are no entries; the source is the MetaData key."""
    values = build([artifact(write_software(tmp_path / "SOFTWARE", full_software_hive()))])
    entries = values["groups"]["wlan_profiles"]["entries"]

    assert entries["268435457"]["value"] == {"ssid": "Skynet", "interface_guid": GUID_IFACE.lower(), "profile_guid": GUID_PROFILE.lower()}
    assert entries["268435458"]["value"]["ssid"] == "ff80"
    assert entries["42"]["value"]["ssid"] == "Hotel"
    assert set(entries) == {"268435457", "268435458", "42"}
    source = entries["268435457"]["sources"][0]
    assert source["key_path"] == f"Microsoft\\WlanSvc\\Interfaces\\{GUID_IFACE}\\Profiles\\{GUID_PROFILE}\\MetaData"
    assert source["value_name"] == "Channel Hints"


def test_known_folders_take_their_names_and_nothing_that_is_not_a_name(tmp_path: Path) -> None:
    """HV-002: `@…` references and GUID strings are not names, and neither is an absent `Name`."""
    values = build([artifact(write_software(tmp_path / "SOFTWARE", full_software_hive()))])
    entries = values["groups"]["known_folders"]["entries"]

    assert entries[GUID_FOLDER.lower()]["value"] == {"name": "Personal"}
    assert set(entries) == {GUID_FOLDER.lower(), GUID_FOLDER_REF_TARGET.lower(), GUID_CLSID_DEFAULT.lower(), GUID_CLSID_FOLDER.lower()}


def test_a_clsid_takes_its_name_from_the_first_stage_that_gives_one(tmp_path: Path) -> None:
    """HV-002: default, then TargetKnownFolder, then the folder of its own GUID, then Desktop and MyComputer."""
    values = build([artifact(write_software(tmp_path / "SOFTWARE", full_software_hive()))])
    entries = values["groups"]["shell_folders"]["entries"]
    folders = values["groups"]["known_folders"]["entries"]

    assert entries[GUID_CLSID_DEFAULT]["value"] == {"name": "This PC"}
    assert entries[GUID_CLSID_REF]["value"] == {"name": "My Video"}
    assert entries[GUID_CLSID_REF]["sources"][0]["key_path"] == folders[GUID_FOLDER_REF_TARGET]["sources"][0]["key_path"]
    assert entries[GUID_CLSID_REF]["sources"][0]["value_name"] == "Name"
    assert entries[GUID_CLSID_FOLDER]["value"] == {"name": "My Documents"}
    assert entries[GUID_CLSID_DESKTOP]["value"] == {"name": "Desktop"}
    assert entries[GUID_CLSID_MYCOMPUTER]["value"] == {"name": "This PC"}
    assert (
        entries[GUID_CLSID_DESKTOP]["sources"][0]["key_path"]
        == f"Microsoft\\Windows\\CurrentVersion\\Explorer\\Desktop\\NameSpace\\{GUID_CLSID_DESKTOP}"
    )
    assert entries[GUID_CLSID_DESKTOP]["sources"][0]["value_name"] == ""
    assert GUID_CLSID_NONE.lower() not in entries


# HV-003: sources that agree and sources that disagree


def software_with_extensions(extensions: dict[str, str]) -> Key:
    root = software_root()
    for guid, name in extensions.items():
        add_srum(root, guid, name=name)
    return root


def test_sources_that_agree_share_one_entry_and_sources_that_do_not_become_conflicts(tmp_path: Path) -> None:
    """HV-003: agreed keys list every source; disagreed keys leave `entries` and appear under `conflicts`."""
    agreed = {GUID_EXT_BOTH: "Alpha", GUID_EXT_NAME: "Gamma"}
    first = write_software(tmp_path / "first", software_with_extensions(agreed))
    second = write_software(tmp_path / "second", software_with_extensions(agreed))
    third = write_software(tmp_path / "third", software_with_extensions({GUID_EXT_BOTH: "Beta"}))

    values = build([artifact(first, "reg-a"), artifact(second, "reg-b"), artifact(third, "reg-c")])
    group = values["groups"]["srum_extensions"]
    both_path = f"Microsoft\\Windows NT\\CurrentVersion\\SRUM\\Extensions\\{GUID_EXT_BOTH}"

    assert group["entries"][GUID_EXT_NAME]["value"] == {"name": "Gamma", "dll_name": None}
    assert [source["artifact_id"] for source in group["entries"][GUID_EXT_NAME]["sources"]] == ["reg-a", "reg-b"]
    assert GUID_EXT_BOTH not in group["entries"]
    assert set(group["conflicts"]) == {GUID_EXT_BOTH}
    alpha_block, beta_block = group["conflicts"][GUID_EXT_BOTH]
    assert alpha_block["value"] == {"name": "Alpha", "dll_name": None}
    assert beta_block["value"] == {"name": "Beta", "dll_name": None}
    assert [source["artifact_id"] for source in alpha_block["sources"]] == ["reg-a", "reg-b"]
    assert [source["artifact_id"] for source in beta_block["sources"]] == ["reg-c"]
    assert all(source["key_path"] == both_path for block in group["conflicts"][GUID_EXT_BOTH] for source in block["sources"])


def test_the_same_profile_index_under_two_interfaces_never_agrees(tmp_path: Path) -> None:
    """HV-003: one ProfileIndex under two interfaces conflicts, same SSID or not: the GUIDs of the value differ."""
    root = software_root()
    add_profile(root, GUID_IFACE, GUID_PROFILE, index=268435457, hints=channel_hints(b"Skynet")[1])
    add_profile(root, GUID_IFACE2, GUID_PROFILE2, index=268435457, hints=channel_hints(b"Skynet")[1])
    add_profile(root, GUID_IFACE3, GUID_PROFILE3, index=268435458, hints=channel_hints(b"Same")[1])
    add_profile(root, GUID_IFACE4, GUID_PROFILE4, index=268435458, hints=channel_hints(b"Different")[1])

    values = build([artifact(write_software(tmp_path / "SOFTWARE", root))])
    group = values["groups"]["wlan_profiles"]

    assert group["entries"] == {}
    first, second = group["conflicts"]["268435457"]
    assert first["value"] == {"ssid": "Skynet", "interface_guid": GUID_IFACE.lower(), "profile_guid": GUID_PROFILE.lower()}
    assert second["value"] == {"ssid": "Skynet", "interface_guid": GUID_IFACE2.lower(), "profile_guid": GUID_PROFILE2.lower()}
    assert [len(block["sources"]) for block in group["conflicts"]["268435458"]] == [1, 1]
    assert {block["value"]["ssid"] for block in group["conflicts"]["268435458"]} == {"Same", "Different"}


# HV-004: what moves a group's digest


def test_the_digest_follows_the_values_and_not_the_sources(tmp_path: Path) -> None:
    """HV-004: sources alone leave the digest; values, keys, and conflicts entering or leaving move it."""
    alpha = write_software(tmp_path / "alpha", software_with_extensions({GUID_EXT_BOTH: "Alpha"}))
    alpha_copy = write_software(tmp_path / "alpha-copy", software_with_extensions({GUID_EXT_BOTH: "Alpha"}))
    beta = write_software(tmp_path / "beta", software_with_extensions({GUID_EXT_BOTH: "Beta"}))
    absent = write_software(tmp_path / "absent", software_root())

    one = build([artifact(alpha)])["groups"]["srum_extensions"]["digest"]
    two_sources = build([artifact(alpha), artifact(alpha_copy)])["groups"]["srum_extensions"]["digest"]
    conflict = build([artifact(alpha), artifact(beta)])["groups"]["srum_extensions"]["digest"]
    gone = build([artifact(alpha)])["groups"]["srum_extensions"]["digest"]
    appeared = build([artifact(absent), artifact(alpha), artifact(beta)])["groups"]["srum_extensions"]["digest"]

    assert one == two_sources
    assert gone == one
    assert conflict != one
    assert appeared != one


def test_a_host_without_a_software_hive_still_holds_all_four_groups(tmp_path: Path) -> None:
    """HV-004: four empty groups, each with the digest of the empty payload; the file is written under the host."""
    system_root = Key("ROOT")
    system_root.add("ControlSet001")
    values = build([artifact(write_software(tmp_path / "SOFTWARE", system_root))])

    assert tuple(values["groups"]) == GROUP_NAMES
    assert values == {
        "case_id": "IR-2024-001",
        "host_id": "DC01",
        "built_at": BUILT_AT,
        "sources": [],
        "groups": {
            name: {"digest": digest_of({"entries": {}, "conflicts": []}), "entries": {}, "conflicts": {}}
            for name in ("srum_extensions", "wlan_profiles", "known_folders", "shell_folders")
        },
    }

    written = write_host_values(tmp_path / "case", values)
    assert written == tmp_path / "case" / "DC01" / "_host_values.json"
    assert json.loads(written.read_text("utf-8")) == values
